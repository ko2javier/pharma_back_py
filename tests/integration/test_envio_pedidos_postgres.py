# tests/integration/test_envio_pedidos_postgres.py
#
# NUEVO (2026-12-20). Del 'aprobado' al stock: enviar al proveedor y recibir. El
# proveedor es el de verdad (app/proveedor), hablado por HTTP en memoria.
import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.exceptions.custom import EstadoNoPermitidoException
from app.models.articulo_model import Articulos
from app.models.outbox_model import Outbox
from app.models.pedido_model import Pedido
from app.models.user_model import Users
from app.proveedor.main import app as proveedor_app
from app.schemas.venta_schema import LineaTicket, TicketCreate
from app.services.pedido_envio import bucle_envio, enviar_aprobados
from app.services.pedido_service import PedidoService
from app.services.venta_service import VentaService

URL = "http://proveedor"
CODIGOS = ["8470001111111", "8470002222222", "8470003333333"]


class Cable(httpx.AsyncBaseTransport):
    """El camino hasta el proveedor, que se puede cortar a la ida o a la vuelta."""

    def __init__(self):
        self.real = httpx.ASGITransport(proveedor_app)
        self.perder_respuestas = 0
        self.cortado_para: set[str] = set()

    async def handle_async_request(self, peticion):
        if any(n.encode() in peticion.content for n in self.cortado_para):
            raise httpx.ConnectError("sin linea")
        respuesta = await self.real.handle_async_request(peticion)
        if self.perder_respuestas:
            self.perder_respuestas -= 1
            raise httpx.ReadTimeout("el proveedor lo tiene, pero la API no lo sabe")
        return respuesta


@pytest.fixture
def cable(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVEEDOR_DB", str(tmp_path / "proveedor.db"))
    return Cable()


@pytest.fixture
async def cliente(cable):
    async with httpx.AsyncClient(transport=cable) as c:
        yield c


@pytest.fixture
def fabrica(engine):
    return async_sessionmaker(engine, autoflush=False, expire_on_commit=False)


async def _pedidos(sesion, *estados: str) -> None:
    """Un articulo con 2 unidades y un pedido de 19 por cada estado."""
    sesion.add(Users(username="jefa", password="x", enabled=True, permiso="ADMIN"))
    for codigo, estado in zip(CODIGOS, estados):
        sesion.add(Articulos(nombre=codigo, categoria="A", precio=3.0, cantidad=2, codigo=codigo))
        await sesion.flush()
        sesion.add(Pedido(codigo=codigo, nombre=codigo, cantidad=19, estado=estado, stock=2, vendidas=20, perdidas=8))
        await sesion.flush()
    await sesion.commit()


async def _todo(sesion, modelo) -> list:
    sesion.expire_all()
    return list((await sesion.execute(select(modelo).order_by(modelo.id))).scalars().all())


async def _en_el_proveedor(cliente) -> list[tuple]:
    # "PED-1-20261220093000" -> "PED-1"
    return [(p["numero"].rsplit("-", 1)[0], p["cantidad"], p["veces"]) for p in (await cliente.get(f"{URL}/pedidos")).json()]


# ----------------------------------------------------------------------- enviar
async def test_solo_se_mandan_los_aprobados(sesion, fabrica, cliente):
    await _pedidos(sesion, "propuesto", "aprobado", "rechazado")

    assert await enviar_aprobados(fabrica, cliente, URL) == 0
    assert await enviar_aprobados(fabrica, cliente, URL) == 0      # ya no queda nada

    assert await _en_el_proveedor(cliente) == [("PED-2", 19, 1)]
    pedidos = await _todo(sesion, Pedido)
    assert [p.estado for p in pedidos] == ["propuesto", "enviado", "rechazado"]
    assert pedidos[1].enviado_en is not None


async def test_si_se_pierde_la_respuesta_se_repite_y_no_se_duplica(sesion, fabrica, cliente, cable):
    """Lo mismo que si la API muriera justo despues de mandarlo."""
    await _pedidos(sesion, "aprobado")
    cable.perder_respuestas = 1

    assert await enviar_aprobados(fabrica, cliente, URL) == 1
    assert (await _todo(sesion, Pedido))[0].estado == "aprobado"
    assert await enviar_aprobados(fabrica, cliente, URL) == 0

    assert (await _todo(sesion, Pedido))[0].estado == "enviado"
    assert await _en_el_proveedor(cliente) == [("PED-1", 19, 2)]   # dos llamadas, un pedido


async def test_un_pedido_que_falla_no_para_a_los_demas(sesion, fabrica, cliente, cable):
    await _pedidos(sesion, "aprobado", "aprobado", "aprobado")
    cable.cortado_para = {"PED-1"}

    assert await enviar_aprobados(fabrica, cliente, URL) == 1

    assert [p.estado for p in await _todo(sesion, Pedido)] == ["aprobado", "enviado", "enviado"]


async def test_el_bucle_insiste_hasta_que_vuelve_el_proveedor(sesion, fabrica, cliente, cable):
    await _pedidos(sesion, "aprobado")
    cable.cortado_para = {"PED-1"}
    esperas = []

    async def dormir(segundos):
        esperas.append(segundos)
        if len(esperas) == 3:
            cable.cortado_para = set()
        if len(esperas) == 4:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await bucle_envio(fabrica, cliente, URL, 5, dormir)

    assert esperas == [10, 20, 40, 5]          # cada vez mas, y al ir bien, normal
    assert (await _todo(sesion, Pedido))[0].estado == "enviado"


async def test_el_numero_no_se_repite_aunque_los_id_vuelvan_a_empezar(sesion, fabrica, cliente):
    """Sin la fecha, el segundo PED-1 pareceria el mismo pedido y no llegaria nada."""
    await _pedidos(sesion, "aprobado")
    await enviar_aprobados(fabrica, cliente, URL)
    pedido = (await _todo(sesion, Pedido))[0]
    pedido.estado, pedido.creado_en = "aprobado", pedido.creado_en + timedelta(days=1)
    await sesion.commit()

    assert await enviar_aprobados(fabrica, cliente, URL) == 0

    assert await _en_el_proveedor(cliente) == [("PED-1", 19, 1), ("PED-1", 19, 1)]


# ---------------------------------------------------------------------- recibir
async def test_recibir_sube_el_stock_y_deja_el_evento(client, autenticar, sesion):
    await _pedidos(sesion, "enviado")
    autenticar(username="jefa")

    r = await client.post("/pedidos/1/recibir")

    assert r.status_code == 200
    assert r.json()["estado"] == "recibido" and r.json()["recibido_en"] is not None
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [21]
    (evento,) = await _todo(sesion, Outbox)
    assert evento.event_type == "stock.changed"
    assert evento.sobre["username"] == "jefa"
    assert evento.sobre["data"] == {"codigo": CODIGOS[0], "cantidad_anterior": 2,
                                    "cantidad_nueva": 21, "motivo": "reposicion"}


@pytest.mark.parametrize("estado", ["propuesto", "aprobado", "rechazado", "recibido"])
async def test_solo_se_recibe_lo_enviado(client, autenticar, sesion, estado):
    await _pedidos(sesion, estado)
    autenticar(username="jefa")

    r = await client.post("/pedidos/1/recibir")

    assert (r.status_code, r.json()) == (409, {"error": f"El pedido 1 está {estado}"})
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [2]
    assert await _todo(sesion, Outbox) == []


async def test_recibir_uno_que_no_existe_da_404(client, autenticar):
    autenticar(username="jefa")
    assert (await client.post("/pedidos/999/recibir")).status_code == 404


async def test_recibir_un_articulo_ya_retirado(client, autenticar, sesion):
    await _pedidos(sesion, "enviado")
    (await _todo(sesion, Articulos))[0].enabled = False
    await sesion.commit()
    autenticar(username="jefa")

    assert (await client.post("/pedidos/1/recibir")).status_code == 200
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [21]


async def _a_la_vez(fabrica, *funciones):
    async def una(f):
        async with fabrica() as s:
            return await f(s)
    return await asyncio.wait_for(asyncio.gather(*map(una, funciones), return_exceptions=True), timeout=30)


async def test_recibir_ocho_veces_a_la_vez_suma_una_sola(sesion, fabrica):
    await _pedidos(sesion, "enviado")

    r = await _a_la_vez(fabrica, *[lambda s: PedidoService.recibir(s, 1, "jefa")] * 8)

    assert sum(isinstance(x, Pedido) for x in r) == 1
    assert sum(isinstance(x, EstadoNoPermitidoException) for x in r) == 7
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [21]


async def test_recibir_mientras_se_vende_no_pierde_unidades(sesion, fabrica):
    await _pedidos(sesion, "enviado")
    (await _todo(sesion, Articulos))[0].cantidad = 50
    await sesion.commit()

    def vender(s):
        return VentaService.registrar_ticket(s, "jefa", TicketCreate(
            dnicliente="99999001S", lineas=[LineaTicket(codigo=CODIGOS[0], cantidad=1)]))

    r = await _a_la_vez(fabrica, *[vender] * 10, lambda s: PedidoService.recibir(s, 1, "jefa"), *[vender] * 10)

    assert [x for x in r if isinstance(x, BaseException)] == []
    assert [a.cantidad for a in await _todo(sesion, Articulos)] == [50 - 20 + 19]
