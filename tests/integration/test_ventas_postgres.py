# tests/integration/test_ventas_postgres.py
#
# Nacio el 2026-11-28, de la revision de fondo del borrado logico. Dos fallos
# que no reventaban:
#
#   * Vender un articulo RETIRADO daba 200: la FK fk_articulos_ventas solo
#     exige que el codigo exista, y el de un retirado existe (sigue ocupado a
#     proposito). Decidido por Jabier: 404, como el resto.
#   * UNA venta con nameproducto NULL (la columna lo admite) tumbaba GET
#     /ventas/all entero con un 500 al serializar -- la pantalla desde la que
#     se cancela, que desde el 28/11 si sabe cancelarla.
from datetime import date, time

from sqlalchemy import func, select

from app.models.articulo_model import Articulos
from app.models.user_model import Users
from app.models.venta_model import Ventas

ACTIVO = "8470001111111"
RETIRADO = "8470002222222"


async def _preparar(sesion) -> None:
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    sesion.add(Articulos(nombre="Ibuprofeno 600mg", categoria="A", precio=3.2, cantidad=10, codigo=ACTIVO))
    sesion.add(Articulos(nombre="Retirado 1g", categoria="A", precio=1.0, cantidad=10, codigo=RETIRADO,
                         enabled=False))
    await sesion.commit()


def _venta(codigo: str) -> dict:
    return {"dnicliente": "00000000T", "nameproducto": "X", "cantidad": 1, "importe": 3.2, "codigo": codigo}


async def _ventas(sesion) -> int:
    return (await sesion.execute(select(func.count()).select_from(Ventas))).scalar_one()


async def test_vender_un_activo_da_200(client, autenticar, sesion):
    """Control: sin el, un 404 de los de abajo podria venir de otra cosa."""
    await _preparar(sesion)
    autenticar()

    assert (await client.post("/ventas/registrar", json=_venta(ACTIVO))).status_code == 200
    assert await _ventas(sesion) == 1


async def test_vender_un_retirado_da_404_y_no_guarda_nada(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar()

    r = await client.post("/ventas/registrar", json=_venta(RETIRADO))

    assert r.status_code == 404
    assert await _ventas(sesion) == 0


async def test_vender_un_codigo_que_no_existe_da_404(client, autenticar, sesion):
    """Antes daba 500: la FK rechazaba el INSERT con un IntegrityError."""
    await _preparar(sesion)
    autenticar()

    assert (await client.post("/ventas/registrar", json=_venta("0000000000000"))).status_code == 404


async def test_un_retirado_en_el_carrito_no_deja_guardar_ninguna_venta(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar()

    r = await client.post("/ventas/registrar/list", json=[_venta(ACTIVO), _venta(ACTIVO), _venta(RETIRADO)])

    assert r.status_code == 404
    assert await _ventas(sesion) == 0


async def test_una_venta_sin_nombre_no_tumba_la_lista(client, autenticar, sesion):
    await _preparar(sesion)
    sesion.add(Ventas(fecha=date(2026, 11, 28), hora=time(12, 0), username="tester", dnicliente="1",
                      nameproducto=None, cantidad=1, importe=3.2, codigo=ACTIVO))
    sesion.add(Ventas(fecha=date(2026, 11, 28), hora=time(12, 1), username="tester", dnicliente="2",
                      nameproducto="Ibuprofeno 600mg", cantidad=1, importe=3.2, codigo=ACTIVO))
    await sesion.commit()
    autenticar()

    todas = await client.get("/ventas/all")
    suyas = await client.get("/ventas/tester")

    assert todas.status_code == 200
    assert sorted((v["nameproducto"] or "") for v in todas.json()) == ["", "Ibuprofeno 600mg"]
    assert suyas.status_code == 200
    assert len(suyas.json()) == 2
