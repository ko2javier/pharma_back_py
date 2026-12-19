# tests/integration/test_pedidos_postgres.py
#
# NUEVO (2026-12-19). Ventas perdidas y pedidos contra un Postgres de verdad: el
# indice de "un solo pedido abierto" y dos personas decidiendo a la vez no se
# pueden ver con la sesion falsa.
import asyncio
from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.exceptions.custom import EstadoNoPermitidoException
from app.models.articulo_model import Articulos
from app.models.outbox_model import Outbox
from app.models.pedido_model import Pedido
from app.models.user_model import Users
from app.models.venta_model import Ventas
from app.models.venta_perdida_model import VentaPerdida
from app.services.pedido_service import PedidoService

IBU, PARA = "8470001111111", "8470002222222"


async def _preparar(sesion, ibu: int = 10, para: int = 10) -> None:
    sesion.add(Users(username="jefa", password="x", enabled=True, permiso="ADMIN"))
    sesion.add_all([
        Articulos(nombre="Ibuprofeno", categoria="A", precio=3.0, cantidad=ibu, codigo=IBU),
        Articulos(nombre="Paracetamol", categoria="A", precio=1.0, cantidad=para, codigo=PARA),
    ])
    await sesion.commit()


async def _vender(sesion, codigo: str, cantidad: int, hace_dias: int = 1) -> None:
    sesion.add(Ventas(fecha=date.today() - timedelta(days=hace_dias), hora=time(12), username="jefa",
                      dnicliente="99999001S", nameproducto="x", cantidad=cantidad, importe=1.0, codigo=codigo))
    await sesion.commit()


async def _todo(sesion, modelo) -> list:
    sesion.expire_all()
    return list((await sesion.execute(select(modelo).order_by(modelo.id))).scalars().all())


# ------------------------------------------------------------- ventas perdidas
async def test_sin_stock_se_apunta_la_perdida_y_nada_mas(client, autenticar, sesion):
    """La primera linea SI tenia stock: sin el rollback, guardar la perdida la
    dejaria vendida."""
    await _preparar(sesion, ibu=10, para=2)
    autenticar(username="jefa")

    r = await client.post("/ventas/ticket", json={"dnicliente": "99999001S", "lineas": [
        {"codigo": IBU, "cantidad": 3}, {"codigo": PARA, "cantidad": 5}]})

    assert r.status_code == 409
    assert r.json()["error"] == "Stock insuficiente de Paracetamol: quedan 2 y se piden 5"
    (perdida,) = await _todo(sesion, VentaPerdida)
    assert (perdida.codigo, perdida.pedidas, perdida.disponibles) == (PARA, 5, 2)
    assert await _todo(sesion, Ventas) == []
    assert await _todo(sesion, Outbox) == []
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [10, 2]


@pytest.mark.parametrize("cantidad,codigo", [(10_000, 409), (10_001, 422), (3_000_000_000, 422)])
async def test_una_cantidad_absurda_no_es_un_500(client, autenticar, sesion, cantidad, codigo):
    """La ultima no cabe en la columna 'pedidas': sin tope, daba 500."""
    await _preparar(sesion)
    autenticar(username="jefa")

    r = await client.post("/ventas/ticket", json={
        "dnicliente": "99999001S", "lineas": [{"codigo": IBU, "cantidad": cantidad}]})

    assert r.status_code == codigo
    assert len(await _todo(sesion, VentaPerdida)) == (1 if codigo == 409 else 0)


# --------------------------------------------------------------------- proponer
async def test_propone_lo_que_falta_y_explica_por_que(client, autenticar, sesion):
    await _preparar(sesion, ibu=2, para=50)
    await _vender(sesion, IBU, 12)
    await _vender(sesion, IBU, 8)
    await _vender(sesion, IBU, 99, hace_dias=40)          # demasiado vieja: no cuenta
    await _vender(sesion, PARA, 20)                       # le sobra stock
    sesion.add_all([VentaPerdida(codigo=IBU, pedidas=4, disponibles=2) for _ in range(2)])
    sesion.add(VentaPerdida(codigo=IBU, pedidas=99, disponibles=2,
                            creada_en=datetime.now(timezone.utc) - timedelta(days=40)))
    await sesion.commit()
    autenticar(username="jefa")

    r = await client.post("/pedidos/proponer")

    # 20 vendidas + 8 perdidas = 28 en 28 dias: una al dia. 21 - 2 = 19.
    assert r.status_code == 200
    (pedido,) = r.json()
    assert {k: pedido[k] for k in ("codigo", "nombre", "cantidad", "estado", "stock", "vendidas", "perdidas")} == {
        "codigo": IBU, "nombre": "Ibuprofeno", "cantidad": 19, "estado": "propuesto",
        "stock": 2, "vendidas": 20, "perdidas": 8}
    assert (await client.get("/pedidos")).json() == [pedido]


async def test_lo_que_esta_bajo_minimos_se_pide_aunque_no_se_haya_vendido(client, autenticar, sesion):
    await _preparar(sesion, ibu=0, para=6)
    autenticar(username="jefa")

    (pedido,) = (await client.post("/pedidos/proponer")).json()

    assert (pedido["codigo"], pedido["cantidad"], pedido["vendidas"], pedido["perdidas"]) == (IBU, 10, 0, 0)


async def test_propone_muchos_articulos_de_una_vez(client, autenticar, sesion):
    """Con los estados del ON CONFLICT como parametros fallaba en el SEXTO: ahi
    Postgres pasa a un plan generico, deja de ver sus valores y ya no reconoce el
    indice parcial. Con uno o dos articulos todo parecia ir bien."""
    await _preparar(sesion)
    codigos = [f"84700033333{n:02d}" for n in range(20)]
    sesion.add_all([Articulos(nombre=c, categoria="A", precio=1.0, cantidad=0, codigo=c) for c in codigos])
    sesion.add_all([VentaPerdida(codigo=c, pedidas=4, disponibles=0) for c in codigos])
    await sesion.commit()
    autenticar(username="jefa")

    r = await client.post("/pedidos/proponer")

    assert r.status_code == 200
    assert [p["codigo"] for p in r.json()] == codigos


async def test_no_se_pide_dos_veces_lo_que_ya_esta_pedido(client, autenticar, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    autenticar(username="jefa")

    (primero,) = (await client.post("/pedidos/proponer")).json()
    assert (await client.post("/pedidos/proponer")).json() == []
    await client.post(f"/pedidos/{primero['id']}/aprobar")
    assert (await client.post("/pedidos/proponer")).json() == []     # aprobado sigue abierto


async def test_lo_rechazado_se_puede_volver_a_proponer(client, autenticar, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    autenticar(username="jefa")
    (primero,) = (await client.post("/pedidos/proponer")).json()

    await client.post(f"/pedidos/{primero['id']}/rechazar")

    assert len((await client.post("/pedidos/proponer")).json()) == 1


async def test_un_articulo_retirado_no_se_pide(client, autenticar, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    (await _todo(sesion, Articulos))[0].enabled = False
    await sesion.commit()
    autenticar(username="jefa")

    assert (await client.post("/pedidos/proponer")).json() == []


async def _a_la_vez(engine, *funciones):
    """Cada una con SU sesion, como peticiones HTTP distintas."""
    fabrica = async_sessionmaker(engine, expire_on_commit=False)

    async def una(f):
        async with fabrica() as s:
            return await f(s)
    return await asyncio.wait_for(asyncio.gather(*map(una, funciones), return_exceptions=True), timeout=30)


async def test_ocho_calculos_a_la_vez_crean_un_solo_pedido(engine, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)

    resultados = await _a_la_vez(engine, *[PedidoService.proponer] * 8)

    assert [r for r in resultados if isinstance(r, BaseException)] == []
    assert sum(len(r) for r in resultados) == 1
    assert len(await _todo(sesion, Pedido)) == 1


# ---------------------------------------------------------------------- decidir
async def test_aprobar_guarda_quien_y_cuando(client, autenticar, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    autenticar(username="jefa")
    (pedido,) = (await client.post("/pedidos/proponer")).json()

    r = await client.post(f"/pedidos/{pedido['id']}/aprobar")

    assert r.status_code == 200
    assert (r.json()["estado"], r.json()["decidido_por"]) == ("aprobado", "jefa")
    assert r.json()["decidido_en"] is not None
    (guardado,) = await _todo(sesion, Pedido)
    assert guardado.estado == "aprobado"


@pytest.mark.parametrize("accion", ["aprobar", "rechazar"])
async def test_decidir_dos_veces_da_409_y_no_cambia_nada(client, autenticar, sesion, accion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    autenticar(username="jefa")
    (pedido,) = (await client.post("/pedidos/proponer")).json()
    await client.post(f"/pedidos/{pedido['id']}/rechazar")

    r = await client.post(f"/pedidos/{pedido['id']}/{accion}")

    assert r.status_code == 409
    assert r.json() == {"error": f"El pedido {pedido['id']} está rechazado"}
    assert (await _todo(sesion, Pedido))[0].estado == "rechazado"


async def test_decidir_uno_que_no_existe_da_404(client, autenticar, sesion):
    autenticar(username="jefa")
    assert (await client.post("/pedidos/999/aprobar")).status_code == 404


async def test_aprobar_y_rechazar_a_la_vez_solo_gana_uno(engine, sesion):
    await _preparar(sesion, ibu=0)
    await _vender(sesion, IBU, 28)
    (pedido,) = await PedidoService.proponer(sesion)

    resultados = await _a_la_vez(engine, *[
        lambda s: PedidoService.aprobar(s, pedido.id, "ana"),
        lambda s: PedidoService.rechazar(s, pedido.id, "luis"),
    ] * 4)

    assert sum(isinstance(r, Pedido) for r in resultados) == 1
    assert sum(isinstance(r, EstadoNoPermitidoException) for r in resultados) == 7
