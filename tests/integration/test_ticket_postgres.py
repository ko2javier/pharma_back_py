# tests/integration/test_ticket_postgres.py
#
# NUEVO (2026-12-19). POST /ventas/ticket contra un Postgres de verdad: que la
# venta, el stock y los eventos se guardan o se deshacen JUNTOS, y que dos
# ventas a la vez no se pisan. Nada de esto se puede ver con la sesion falsa.
import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.exceptions.custom import InsufficientStockException
from app.models.articulo_model import Articulos
from app.models.outbox_model import Outbox
from app.models.user_model import Users
from app.models.venta_model import Ventas
from app.schemas.venta_schema import LineaTicket, TicketCreate
from app.services.venta_service import VentaService

IBU = "8470001111111"
PARA = "8470002222222"
RETIRADO = "8470003333333"


async def _preparar(sesion, ibu: int = 10, para: int = 10) -> None:
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="SELLER"))
    sesion.add_all([
        Articulos(nombre="Ibuprofeno", categoria="A", precio=3.35, cantidad=ibu, codigo=IBU),
        Articulos(nombre="Paracetamol", categoria="A", precio=1.1, cantidad=para, codigo=PARA),
        Articulos(nombre="Retirado", categoria="A", precio=1.0, cantidad=5, codigo=RETIRADO, enabled=False),
    ])
    await sesion.commit()


def _ticket(*lineas: tuple[str, int]) -> dict:
    return {"dnicliente": "99999001S", "lineas": [{"codigo": c, "cantidad": n} for c, n in lineas]}


async def _estado(sesion) -> tuple[dict[str, int], list[Ventas], list[Outbox]]:
    sesion.expire_all()
    stock = dict((await sesion.execute(select(Articulos.codigo, Articulos.cantidad))).tuples().all())
    ventas = (await sesion.execute(select(Ventas).order_by(Ventas.id))).scalars().all()
    eventos = (await sesion.execute(select(Outbox).order_by(Outbox.id))).scalars().all()
    return stock, list(ventas), list(eventos)


async def test_vende_baja_el_stock_y_deja_los_eventos(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar(username="tester", permiso="SELLER")

    r = await client.post("/ventas/ticket", json=_ticket((IBU, 3), (PARA, 1)))

    assert r.status_code == 201
    stock, ventas, eventos = await _estado(sesion)
    assert (stock[IBU], stock[PARA]) == (7, 9)
    assert [(v.codigo, v.nameproducto, v.importe) for v in ventas] == [
        (IBU, "Ibuprofeno", 10.05), (PARA, "Paracetamol", 1.1)]
    assert [e.event_type for e in eventos] == ["sale.registered", "stock.changed"] * 2
    assert len({e.sobre["ticket_id"] for e in eventos if e.event_type == "sale.registered"}) == 1
    # El venta_id del evento es el id real, y aun no los ha mandado nadie a Kafka.
    assert [e.sobre["data"]["venta_id"] for e in eventos[::2]] == [v.id for v in ventas]
    assert all(e.enviado_en is None and e.creado_en is not None for e in eventos)
    assert eventos[1].sobre["data"] == {
        "codigo": IBU, "cantidad_anterior": 10, "cantidad_nueva": 7, "motivo": "venta"}


async def test_el_precio_lo_pone_el_servidor_aunque_el_cliente_mande_otro(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar(username="tester", permiso="SELLER")
    cuerpo = _ticket((IBU, 2))
    cuerpo["lineas"][0]["importe"] = 0

    r = await client.post("/ventas/ticket", json=cuerpo)

    assert r.json()[0]["importe"] == 6.7


@pytest.mark.parametrize("mala,codigo_http", [
    ((PARA, 11), 409),
    ((RETIRADO, 1), 404),
    (("0000000000000", 1), 404),
], ids=["sin_stock", "retirado", "no_existe"])
async def test_si_falla_la_segunda_linea_no_se_guarda_nada(client, autenticar, sesion, mala, codigo_http):
    await _preparar(sesion)
    autenticar(username="tester", permiso="SELLER")

    r = await client.post("/ventas/ticket", json=_ticket((IBU, 3), mala))

    assert r.status_code == codigo_http
    stock, ventas, eventos = await _estado(sesion)
    assert (stock[IBU], stock[PARA], ventas, eventos) == (10, 10, [], [])


async def test_dos_lineas_del_mismo_articulo_no_venden_mas_de_lo_que_hay(client, autenticar, sesion):
    await _preparar(sesion, ibu=5)
    autenticar(username="tester", permiso="SELLER")

    r = await client.post("/ventas/ticket", json=_ticket((IBU, 3), (IBU, 3)))

    assert r.status_code == 409
    stock, ventas, _ = await _estado(sesion)
    assert (stock[IBU], ventas) == (5, [])


async def _comprar_a_la_vez(engine, *compras: list[tuple[str, int]]):
    """Cada compra con SU sesion, como dos peticiones HTTP de verdad."""
    fabrica = async_sessionmaker(engine, expire_on_commit=False)

    async def una(lineas):
        async with fabrica() as s:
            ticket = TicketCreate(dnicliente="99999001S",
                                  lineas=[LineaTicket(codigo=c, cantidad=n) for c, n in lineas])
            return await VentaService.registrar_ticket(s, "tester", ticket)

    return await asyncio.wait_for(
        asyncio.gather(*(una(c) for c in compras), return_exceptions=True), timeout=30)


async def test_la_ultima_caja_solo_la_compra_uno(engine, sesion):
    await _preparar(sesion, ibu=1)

    resultados = await _comprar_a_la_vez(engine, *[[(IBU, 1)]] * 8)

    assert sum(isinstance(r, list) for r in resultados) == 1
    assert sum(isinstance(r, InsufficientStockException) for r in resultados) == 7
    stock, ventas, _ = await _estado(sesion)
    assert (stock[IBU], len(ventas)) == (0, 1)


async def test_muchos_a_la_vez_con_los_articulos_en_orden_contrario(engine, sesion):
    """Veinte tickets a la vez: ninguno falla y las cuentas cuadran.

    Falla si se quita el with_for_update. Quitar solo el order_by NO lo pone
    rojo (medido): con esta tabla, Postgres recorre las filas en el mismo
    orden para todos. El order_by esta para no depender de ese plan.
    """
    await _preparar(sesion, ibu=50, para=50)

    resultados = await _comprar_a_la_vez(
        engine, *[[(IBU, 1), (PARA, 1)], [(PARA, 1), (IBU, 1)]] * 10)

    assert [r for r in resultados if isinstance(r, BaseException)] == []
    stock, ventas, eventos = await _estado(sesion)
    assert (stock[IBU], stock[PARA], len(ventas), len(eventos)) == (30, 30, 40, 80)
