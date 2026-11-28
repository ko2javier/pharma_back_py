# tests/integration/test_venta_cancelada_postgres.py
#
# Primer test del nivel 3. Fija una divergencia entre el modelo y el esquema
# REAL que los 195 tests no pueden ver (era el de Aiven, y el de Postgres lo
# conserva a proposito, ver tests/schema.sql):
#
#     ventas.nameproducto               varchar(100)  DEFAULT NULL   <- admite NULL
#     ventas_canceladas.nombre_producto varchar(255)  NOT NULL       <- no lo admite
#
# cancelar_venta copia uno en otro. Una venta sin nombre de producto no se
# puede cancelar: el INSERT revienta con un not_null_violation (SQLSTATE 23502;
# en MySQL era el ERROR 1048) y el cliente recibe un 500.
# El modelo VentaCancelada declara la columna Optional, la fabrica del
# conftest de arriba la construye con None, y con la sesion falsa todo pasa.
#
# ANTES (hasta el 2026-11-28) eran tests de CARACTERIZACION: fijaban ese 500
# a proposito, con "que hacer con una venta sin nombre esta sin decidir".
# Decidido por Jabier el 28/11: se usa el nombre del ARTICULO. Los dos tests
# que fijaban el 500 se pusieron rojos con el cambio, como estaba previsto, y
# ahora fijan lo contrario.
#
# AMPLIADO el 2026-10-18: cancelar devuelve al stock lo vendido. El 500 de la
# venta sin nombre era ademas la prueba de atomicidad de las tres escrituras
# (el fallo llegaba DESPUES de sumar el stock). Al desaparecer el 500, esa
# prueba se rehace provocando el fallo de otra manera: ver
# test_si_falla_la_cancelacion_el_stock_no_sube.
from datetime import date, time

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models.articulo_model import Articulos
from app.models.user_model import Users
from app.models.venta_cancelada_model import CancellationStatus, VentaCancelada
from app.models.venta_model import Ventas
from app.services.venta_service import VentaService

CODIGO = "8470001234567"
STOCK_INICIAL = 50
VENDIDAS = 2


async def _preparar_venta(sesion, nameproducto: str | None, enabled: bool = True) -> int:
    """Una venta confirmada en la base, con su usuario y su articulo.

    El usuario y el articulo no son relleno: fk_usuario_ventas y
    fk_articulos_ventas obligan a que existan. Sin ellos el INSERT de la
    venta falla -- es la primera prueba de que este esquema SI tiene las
    claves ajenas que un create_all() no habria puesto.
    """
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    sesion.add(Articulos(nombre="Ibuprofeno 600mg", categoria="Antiinflamatorio",
                         precio=12.95, cantidad=STOCK_INICIAL, codigo=CODIGO,
                         enabled=enabled))
    await sesion.flush()
    venta = Ventas(fecha=date(2026, 10, 13), hora=time(13, 45), username="tester",
                   dnicliente="12345678A", nameproducto=nameproducto,
                   cantidad=VENDIDAS, importe=25.90, codigo=CODIGO)
    sesion.add(venta)
    await sesion.commit()
    return venta.id


async def _contar(sesion, modelo) -> int:
    return (await sesion.execute(select(func.count()).select_from(modelo))).scalar_one()


async def _articulo(sesion) -> tuple[int, bool]:
    """(cantidad, enabled) tal como estan en la base. Se leen las columnas y no
    el objeto: el de la sesion del test es la foto de _preparar_venta, y la
    peticion escribio con OTRA sesion."""
    fila = (await sesion.execute(
        select(Articulos.cantidad, Articulos.enabled).where(Articulos.codigo == CODIGO)
    )).one()
    return fila.cantidad, fila.enabled


# -------------------------------------------------------------------------
# Venta sin nombre: se cancela con el nombre del articulo (2026-11-28)
# -------------------------------------------------------------------------
# ANTES:
#     test_cancelar_venta_sin_nombre_revienta_con_not_null_violation
#         -> pytest.raises(IntegrityError), sqlstate 23502, en nombre_producto
#     test_endpoint_cancelar_venta_sin_nombre_hoy_da_500_y_no_borra
#         -> 500, la venta seguia, 0 cancelaciones, stock sin tocar
@pytest.mark.parametrize("sin_nombre", [None, "", "   "])
async def test_cancelar_venta_sin_nombre_usa_el_del_articulo(client, autenticar, sesion, sin_nombre):
    """None es lo que deja la columna (admite NULL, ventas del Java); "" se
    trata igual porque tampoco es un nombre."""
    id_venta = await _preparar_venta(sesion, nameproducto=sin_nombre)
    autenticar()

    r = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})

    assert r.status_code == 200
    assert await _contar(sesion, Ventas) == 0
    cancelacion = (await sesion.execute(select(VentaCancelada))).scalar_one()
    assert cancelacion.nombre_producto == "Ibuprofeno 600mg"
    assert await _articulo(sesion) == (STOCK_INICIAL + VENDIDAS, True)


async def test_cancelar_venta_sin_nombre_de_un_articulo_retirado(client, autenticar, sesion):
    """El nombre sale del articulo aunque este retirado: es el mismo que se
    usa para reponer el stock, y find_by_codigo_incluso_retirados lo trae."""
    id_venta = await _preparar_venta(sesion, nameproducto=None, enabled=False)
    autenticar()

    r = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})

    assert r.status_code == 200
    cancelacion = (await sesion.execute(select(VentaCancelada))).scalar_one()
    assert cancelacion.nombre_producto == "Ibuprofeno 600mg"


# -------------------------------------------------------------------------
# Atomicidad de las tres escrituras
# -------------------------------------------------------------------------
async def test_si_falla_la_cancelacion_el_stock_no_sube(sesion):
    """Sustituye a la prueba de atomicidad que daba la venta sin nombre.

    El fallo se provoca en la TERCERA escritura, despues de sumar el stock:
    responsable=None choca con el NOT NULL de ventas_canceladas.responsable.
    Desde HTTP no se puede (el endpoint exige ?responsable=), por eso se llama
    al service. Si el stock quedara subido tras el error, la transaccion
    estaria partida.
    """
    id_venta = await _preparar_venta(sesion, nameproducto="Ibuprofeno 600mg")

    with pytest.raises(IntegrityError) as error:
        await VentaService.cancelar_venta(sesion, id_venta, None)
    assert error.value.orig.sqlstate == "23502"
    assert "responsable" in str(error.value.orig)

    # Lo que hace get_db al salir sin commit: ROLLBACK.
    await sesion.rollback()
    assert await _contar(sesion, Ventas) == 1
    assert await _contar(sesion, VentaCancelada) == 0
    assert await _articulo(sesion) == (STOCK_INICIAL, True)


# -------------------------------------------------------------------------
# Control: con nombre, la misma cancelacion funciona
# -------------------------------------------------------------------------
async def test_endpoint_cancelar_venta_con_nombre_da_200(client, autenticar, sesion):
    """Sin este, el 500 de arriba podria venir de cualquier otra cosa
    (el contenedor, la fixture, la autenticacion) y el test pasaria igual."""
    id_venta = await _preparar_venta(sesion, nameproducto="Ibuprofeno 600mg")
    autenticar()

    r = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})

    assert r.status_code == 200
    assert await _contar(sesion, Ventas) == 0
    cancelacion = (await sesion.execute(select(VentaCancelada))).scalar_one()
    assert cancelacion.nombre_producto == "Ibuprofeno 600mg"
    assert cancelacion.responsable == "admin"
    assert cancelacion.status == CancellationStatus.CANCELLED
    # numeric(10,2) en ventas_canceladas, double en ventas: la base lo
    # devuelve como Decimal y SQLAlchemy (Double en el modelo) lo convierte a
    # float. Era igual con el decimal de MySQL.
    assert cancelacion.importe == pytest.approx(25.90)
    # Y lo vendido volvio al stock.
    assert await _articulo(sesion) == (STOCK_INICIAL + VENDIDAS, True)


# -------------------------------------------------------------------------
# Reponer stock (2026-10-18)
# -------------------------------------------------------------------------
async def test_cancelar_repone_el_stock_aunque_el_articulo_este_retirado(client, autenticar, sesion):
    """Retirado o no, se hace lo mismo. El retirado sigue retirado: solo
    cambia su cantidad, que no se ve en ningun listado."""
    id_venta = await _preparar_venta(sesion, nameproducto="Ibuprofeno 600mg", enabled=False)
    autenticar()

    r = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})

    assert r.status_code == 200
    assert await _articulo(sesion) == (STOCK_INICIAL + VENDIDAS, False)


async def test_cancelar_dos_veces_no_repone_dos_veces(client, autenticar, sesion):
    """La venta se borra al cancelarla, asi que la segunda vez no la
    encuentra: 404, y el stock se queda como tras la primera."""
    id_venta = await _preparar_venta(sesion, nameproducto="Ibuprofeno 600mg")
    autenticar()

    primera = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})
    segunda = await client.delete(f"/ventas/cancelar/{id_venta}", params={"responsable": "admin"})

    assert primera.status_code == 200
    assert segunda.status_code == 404
    assert await _articulo(sesion) == (STOCK_INICIAL + VENDIDAS, True)
    assert await _contar(sesion, VentaCancelada) == 1
