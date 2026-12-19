# tests/test_venta_service.py
#
# NIVEL 1: el service de ventas con los repositorios sustituidos.
#
# Lo que importa aqui es cancelar_venta, que es la UNICA transaccion de
# varias escrituras del proyecto: devuelve al stock lo vendido (desde el
# 2026-10-18), copia la venta al historial de cancelaciones y borra la
# original. Si se partiera en varios commits, un fallo intermedio dejaria la
# venta duplicada (en ventas y en canceladas), desaparecida de las dos, o el
# stock repuesto sin cancelacion. Por HTTP esto no se ve: el codigo seria 200
# igual.
from datetime import date, datetime
from unittest.mock import AsyncMock

import pytest

from app.exceptions.custom import InsufficientStockException, ResourceNotFoundException
from app.models.venta_cancelada_model import CancellationStatus
from app.repositories.articulo_repository import ArticuloRepository
from app.repositories.venta_cancelada_repository import VentaCanceladaRepository
from app.repositories.venta_repository import VentaRepository
from app.schemas.venta_schema import LineaTicket, TicketCreate
from app.services.venta_service import VentaService
from tests.conftest import construir_articulo, construir_venta

CODIGO = "8470001234567"


@pytest.fixture
def repo(monkeypatch):
    espias = {}
    for nombre in ("find_all", "find_by_username", "find_by_id", "save", "delete"):
        espia = AsyncMock()
        monkeypatch.setattr(VentaRepository, nombre, espia)
        espias[nombre] = espia
    espia_cancelada = AsyncMock()
    monkeypatch.setattr(VentaCanceladaRepository, "save", espia_cancelada)
    espias["save_cancelada"] = espia_cancelada
    # El articulo al que cancelar_venta devuelve el stock. Por defecto uno
    # activo con 50 unidades; sin este espia, el repositorio de verdad correria
    # contra la sesion falsa y devolveria un mock en vez de un articulo.
    espia_articulo = AsyncMock(return_value=construir_articulo(cantidad=50))
    monkeypatch.setattr(ArticuloRepository, "find_by_codigo_incluso_retirados", espia_articulo)
    espias["articulo"] = espia_articulo
    # Los articulos que registrar_ticket bloquea: {codigo: articulo}.
    espia_bloqueados = AsyncMock(return_value={CODIGO: construir_articulo(cantidad=50, codigo=CODIGO, precio=12.95)})
    monkeypatch.setattr(ArticuloRepository, "find_by_codigos_bloqueando", espia_bloqueados)
    espias["bloqueados"] = espia_bloqueados
    return espias


def _ticket(*cantidades: int, codigo: str = CODIGO) -> TicketCreate:
    return TicketCreate(dnicliente="99999001S",
                        lineas=[LineaTicket(codigo=codigo, cantidad=n) for n in cantidades])


def _eventos(sesion, tipo: str):
    """Las filas Outbox de ese tipo que el service anadio a la sesion falsa."""
    return [c.args[0] for c in sesion.add.call_args_list if c.args[0].event_type == tipo]


# -------------------------------------------------------------------------
# registrar_ticket (2026-12-19). Que se deshace todo si algo falla, y las
# compras a la vez, se prueban contra Postgres en test_ticket_postgres.py.
# -------------------------------------------------------------------------
async def test_fecha_hora_vendedor_nombre_e_importe_los_pone_el_servidor(sesion, repo):
    (venta,) = await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(2))

    assert venta.fecha == date.today()
    assert venta.hora is not None
    assert venta.username == "vendedor7"
    assert venta.nameproducto == repo["bloqueados"].return_value[CODIGO].nombre
    assert venta.importe == 25.90


async def test_tres_lineas_un_solo_commit_y_al_final(sesion, repo):
    orden = []
    repo["save"].side_effect = lambda *_: orden.append("save")
    sesion.commit.side_effect = lambda: orden.append("commit")

    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(1, 1, 1))

    assert orden == ["save", "save", "save", "commit"]


async def test_vender_exactamente_todas_las_unidades_esta_permitido(sesion, repo):
    """El limite exacto: la condicion es "<", no "<="."""
    articulo = construir_articulo(cantidad=2, codigo=CODIGO)
    repo["bloqueados"].return_value = {CODIGO: articulo}

    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(2))

    assert articulo.cantidad == 0


async def test_sin_stock_deshace_el_ticket_y_despues_apunta_la_venta_perdida(sesion, repo):
    orden = []
    sesion.rollback.side_effect = lambda: orden.append("rollback")
    sesion.add.side_effect = lambda fila: orden.append(type(fila).__name__)
    sesion.commit.side_effect = lambda: orden.append("commit")
    repo["bloqueados"].return_value = {CODIGO: construir_articulo(cantidad=2, codigo=CODIGO)}

    with pytest.raises(InsufficientStockException) as fallo:
        await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(5))

    assert "quedan 2" in str(fallo.value)
    assert "se piden 5" in str(fallo.value)
    assert orden == ["rollback", "VentaPerdida", "commit"]


async def test_un_articulo_inexistente_o_retirado_da_404_y_no_confirma(sesion, repo):
    repo["bloqueados"].return_value = {}

    with pytest.raises(ResourceNotFoundException):
        await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(1))

    repo["save"].assert_not_awaited()
    sesion.commit.assert_not_awaited()


async def test_cada_linea_deja_su_venta_y_su_stock_con_el_mismo_ticket(sesion, repo):
    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(2, 3), "10.0.0.5")

    ventas, stock = _eventos(sesion, "sale.registered"), _eventos(sesion, "stock.changed")
    assert (len(ventas), len(stock)) == (2, 2)
    assert {e.clave for e in ventas + stock} == {CODIGO}
    assert len({e.sobre["ticket_id"] for e in ventas}) == 1
    assert ventas[0].sobre["ticket_id"] is not None
    assert len({e.event_id for e in ventas + stock}) == 4
    # La segunda linea parte de lo que dejo la primera: 50 -> 48 -> 45.
    assert [(e.sobre["data"]["cantidad_anterior"], e.sobre["data"]["cantidad_nueva"]) for e in stock] == [
        (50, 48), (48, 45)]


async def test_el_sobre_lleva_usuario_ip_productor_y_fecha_con_zona(sesion, repo):
    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(2), "10.0.0.5")

    sobre = _eventos(sesion, "sale.registered")[0].sobre
    assert sobre["username"] == "vendedor7"
    assert sobre["client_ip"] == "10.0.0.5"
    assert sobre["producer"] == "pharma-api-py"
    assert datetime.fromisoformat(sobre["occurred_at"]).utcoffset() is not None
    assert sobre["data"]["cantidad"] == 2
    assert sobre["data"]["dnicliente"] == "99999001S"


async def test_dos_peticiones_distintas_no_comparten_ticket(sesion, repo):
    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(1))
    await VentaService.registrar_ticket(sesion, "vendedor7", _ticket(1))

    a, b = _eventos(sesion, "sale.registered")
    assert a.sobre["ticket_id"] != b.sobre["ticket_id"]


# -------------------------------------------------------------------------
# cancelar_venta: la transaccion de varias escrituras
# -------------------------------------------------------------------------
async def test_cancelar_copia_la_venta_al_historial_y_borra_la_original(sesion, repo):
    original = construir_venta(id=42, nameproducto="Nolotil", cantidad=3, importe=15.0)
    repo["find_by_id"].return_value = original

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    # 1. Se guardo la cancelacion con los datos copiados de la venta.
    copia = repo["save_cancelada"].await_args.args[1]
    assert copia.nombre_producto == "Nolotil"
    assert copia.cantidad == 3
    assert copia.importe == 15.0
    assert copia.status == CancellationStatus.CANCELLED
    # 2. Y se borro la original.
    repo["delete"].assert_awaited_once()
    assert repo["delete"].await_args.args[1] is original


async def test_las_escrituras_van_en_un_solo_commit(sesion, repo):
    """Es el @Transactional. Un commit, no dos: si el DELETE fallara despues
    de un commit del INSERT, la venta estaria a la vez cancelada y viva."""
    repo["find_by_id"].return_value = construir_venta(id=42)

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    assert sesion.commit.await_count == 1


async def test_el_responsable_que_firma_es_el_que_se_pasa_por_parametro(sesion, repo):
    """Y no el usuario autenticado: son dos cosas distintas a proposito. El
    Java tampoco lo valida — se puede firmar una cancelacion con el nombre de
    otro —, por eso el activity_log guarda ademas el username del token."""
    repo["find_by_id"].return_value = construir_venta(id=42)

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    copia = repo["save_cancelada"].await_args.args[1]
    assert copia.responsable == "el_jefe"


async def test_cancelar_una_venta_inexistente_no_escribe_nada(sesion, repo):
    """Y lanza la excepcion del 404, no un ValueError: eso daba 500."""
    repo["find_by_id"].return_value = None

    with pytest.raises(ResourceNotFoundException):
        await VentaService.cancelar_venta(sesion, 999, "el_jefe")

    repo["save_cancelada"].assert_not_awaited()
    repo["delete"].assert_not_awaited()
    repo["articulo"].assert_not_awaited()
    sesion.commit.assert_not_awaited()


# -------------------------------------------------------------------------
# cancelar_venta: devolver al stock lo vendido (2026-10-18)
# -------------------------------------------------------------------------
async def test_cancelar_devuelve_al_stock_lo_vendido(sesion, repo):
    articulo = construir_articulo(cantidad=50, codigo="8470001234567")
    repo["articulo"].return_value = articulo
    repo["find_by_id"].return_value = construir_venta(id=42, cantidad=3, codigo="8470001234567")

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    assert articulo.cantidad == 53
    # Se busca por el codigo de la VENTA, que es la FK, y no por el nombre.
    assert repo["articulo"].await_args.args[1] == "8470001234567"


async def test_cancelar_repone_igual_si_el_articulo_esta_retirado(sesion, repo):
    """La decision del 2026-10-18: retirado o no, se hace lo mismo. El
    retirado sigue retirado -- solo cambia su cantidad."""
    articulo = construir_articulo(cantidad=50, enabled=False)
    repo["articulo"].return_value = articulo
    repo["find_by_id"].return_value = construir_venta(id=42, cantidad=3)

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    assert articulo.cantidad == 53
    assert articulo.enabled is False


async def test_si_el_articulo_no_existe_no_cancela_sin_reponer(sesion, repo):
    """No deberia pasar nunca: la FK lo impide. Si pasa, revienta antes de
    escribir nada, en vez de cancelar en silencio sin devolver el stock."""
    repo["articulo"].return_value = None
    repo["find_by_id"].return_value = construir_venta(id=42)

    with pytest.raises(RuntimeError):
        await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    repo["save_cancelada"].assert_not_awaited()
    repo["delete"].assert_not_awaited()
    sesion.commit.assert_not_awaited()


# -------------------------------------------------------------------------
# NUEVO (2026-12-12): el evento sale en la outbox, en el mismo commit
# -------------------------------------------------------------------------
# -------------------------------------------------------------------------
# NUEVO (2026-12-12): cancelar_venta deja sale.cancelled + stock.changed
# -------------------------------------------------------------------------
async def test_cancelar_emite_sale_cancelled_y_stock_changed_con_cantidades_absolutas(sesion, repo):
    repo["find_by_id"].return_value = construir_venta(id=42, nameproducto="Nolotil", cantidad=3, importe=15.0)
    # El articulo tiene 50 antes de reponer: 50 -> 53.

    await VentaService.cancelar_venta(sesion, 42, "el_jefe", "admin1", "10.0.0.5")

    eventos = [c.args[0] for c in sesion.add.call_args_list]
    por_tipo = {e.event_type: e for e in eventos}
    assert sorted(por_tipo) == ["sale.cancelled", "stock.changed"]
    assert all(e.clave == "8470001234567" for e in eventos)
    assert all(e.sobre["username"] == "admin1" for e in eventos)  # quien lo pide, no el responsable
    assert por_tipo["sale.cancelled"].sobre["data"] == {
        "venta_id": 42, "codigo": "8470001234567", "nameproducto": "Nolotil",
        "cantidad": 3, "importe": 15.0, "responsable": "el_jefe",
    }
    assert por_tipo["stock.changed"].sobre["data"] == {
        "codigo": "8470001234567", "cantidad_anterior": 50, "cantidad_nueva": 53, "motivo": "cancelacion",
    }


async def test_cancelar_una_venta_inexistente_no_deja_eventos(sesion, repo):
    repo["find_by_id"].return_value = None

    with pytest.raises(ResourceNotFoundException):
        await VentaService.cancelar_venta(sesion, 999, "el_jefe")

    sesion.add.assert_not_called()


async def test_los_eventos_de_cancelar_se_anaden_antes_del_commit(sesion, repo):
    """Si el commit fuera antes, la cancelacion quedaria hecha y sin evento:
    el worker nunca se enteraria."""
    repo["find_by_id"].return_value = construir_venta(id=42)
    orden = []
    sesion.add.side_effect = lambda fila: orden.append("add")
    sesion.commit.side_effect = lambda: orden.append("commit")

    await VentaService.cancelar_venta(sesion, 42, "el_jefe")

    assert orden == ["add", "add", "commit"]
