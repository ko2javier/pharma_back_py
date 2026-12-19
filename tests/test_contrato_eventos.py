# tests/test_contrato_eventos.py
#
# Lo que pharma escribe en la outbox tiene que pasar por los modelos Pydantic
# del worker que lo va a leer. Los modelos de abajo son una COPIA de
# pharma_events_worker_py/app/eventos.py (solo lo que necesita sale.registered)
# y hay que mantenerlos en sincronia a mano: si el worker cambia, cambia aqui.
# (12/12/2026: ahora tambien VentaCancelada y StockCambiado, al final del fichero.)
import json
from decimal import Decimal
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from app.services.outbox_service import OutboxService

TipoEvento = Literal[
    "sale.registered", "sale.cancelled", "stock.changed",
    "article.created", "article.updated", "article.retired", "article.aemps_linked",
]


class Sobre(BaseModel):
    event_id: UUID
    event_type: TipoEvento
    occurred_at: AwareDatetime
    producer: str
    username: str
    client_ip: str | None = None
    ticket_id: UUID | None = None
    data: dict[str, Any]


class VentaRegistrada(BaseModel):
    venta_id: int
    codigo: str = Field(max_length=13)
    nameproducto: str
    cantidad: int = Field(gt=0)
    importe: Decimal
    dnicliente: str | None = None


def _sobre_de_venta() -> dict:
    sesion = MagicMock()
    fila = OutboxService.anadir(
        sesion, "sale.registered", "8470001234567", "vendedor7", "10.0.0.5",
        {"venta_id": 7, "codigo": "8470001234567", "nameproducto": "Ibuprofeno 600mg",
         "cantidad": 2, "importe": 25.9, "dnicliente": "12345678A"},
        ticket_id=uuid4(),
    )
    # Pasa por json como pasara por Kafka: lo que cuenta es el texto, no el dict.
    return json.loads(json.dumps(fila.sobre))


def test_el_sobre_de_pharma_valida_con_el_modelo_del_worker():
    sobre = Sobre.model_validate(_sobre_de_venta())
    datos = VentaRegistrada.model_validate(sobre.data)

    assert sobre.event_type == "sale.registered"
    assert sobre.ticket_id is not None
    assert datos.importe == Decimal("25.9")
    assert datos.venta_id == 7


def test_una_fecha_sin_zona_no_valida():
    """Control: prueba que el modelo copiado SI rechaza lo que el contrato prohibe."""
    malo = _sobre_de_venta()
    malo["occurred_at"] = "2026-12-12T10:00:00"

    with pytest.raises(ValidationError):
        Sobre.model_validate(malo)


# -------------------------------------------------------------------------
# NUEVO (2026-12-12): un sobre de CADA tipo nuevo, producido por el service
# de verdad (con repositorios y sesion falsos) y validado con la copia del
# modelo del worker. Asi, si el service cambia un campo, esto lo canta.
#
# VentaCancelada y StockCambiado son copia de pharma_events_worker_py/app/eventos.py
# (lineas 61-75). El worker NO tiene modelo para los article.*: de ellos solo se
# puede validar el sobre; sus campos se fijan en test_articulo_service.py.
# -------------------------------------------------------------------------
class VentaCancelada(BaseModel):
    venta_id: int
    codigo: str = Field(max_length=13)
    nameproducto: str
    cantidad: int
    importe: Decimal
    responsable: str


class StockCambiado(BaseModel):
    codigo: str = Field(max_length=13)
    cantidad_anterior: int
    cantidad_nueva: int = Field(ge=0)
    motivo: Literal["venta", "cancelacion", "ajuste", "reposicion"]


@pytest.fixture
def repos(monkeypatch):
    from app.repositories.articulo_repository import ArticuloRepository
    from app.repositories.venta_cancelada_repository import VentaCanceladaRepository
    from app.repositories.venta_repository import VentaRepository
    from tests.conftest import construir_articulo, construir_venta

    for clase, nombres in (
        (ArticuloRepository, ("find_by_codigo", "find_by_id", "codigo_en_uso", "save",
                              "find_by_codigo_incluso_retirados", "find_by_codigos_bloqueando")),
        (VentaRepository, ("find_by_id", "save", "delete")),
        (VentaCanceladaRepository, ("save",)),
    ):
        for nombre in nombres:
            monkeypatch.setattr(clase, nombre, AsyncMock())
    ArticuloRepository.find_by_codigo.return_value = construir_articulo(cantidad=50, precio=12.95)
    ArticuloRepository.find_by_id.return_value = construir_articulo(cantidad=50)
    ArticuloRepository.find_by_codigo_incluso_retirados.return_value = construir_articulo(cantidad=50)
    ArticuloRepository.codigo_en_uso.return_value = False
    VentaRepository.find_by_id.return_value = construir_venta(id=42, cantidad=3, importe=15.0)


def _sobres(sesion) -> list[dict]:
    """Los sobres que el service anadio a la sesion, pasados por json como en Kafka."""
    return [json.loads(json.dumps(c.args[0].sobre)) for c in sesion.add.call_args_list]


async def test_sale_cancelled_y_stock_changed_de_cancelar_validan_con_el_worker(sesion, repos):
    from app.services.venta_service import VentaService

    await VentaService.cancelar_venta(sesion, 42, "el_jefe", "admin1", "10.0.0.5")

    por_tipo = {Sobre.model_validate(s).event_type: Sobre.model_validate(s) for s in _sobres(sesion)}
    cancelada = VentaCancelada.model_validate(por_tipo["sale.cancelled"].data)
    stock = StockCambiado.model_validate(por_tipo["stock.changed"].data)
    assert cancelada.venta_id == 42 and cancelada.responsable == "el_jefe"
    assert (stock.cantidad_anterior, stock.cantidad_nueva, stock.motivo) == (50, 53, "cancelacion")


async def test_los_eventos_de_un_ticket_validan_con_el_worker(sesion, repos):
    from app.repositories.articulo_repository import ArticuloRepository
    from app.repositories.venta_repository import VentaRepository
    from app.schemas.venta_schema import LineaTicket, TicketCreate
    from app.services.venta_service import VentaService
    from tests.conftest import construir_articulo

    codigo = "8470001234567"
    ArticuloRepository.find_by_codigos_bloqueando.return_value = {
        codigo: construir_articulo(cantidad=50, codigo=codigo)}

    async def save(_, venta):
        venta.id = 7   # en la base de verdad lo pone el flush
    VentaRepository.save.side_effect = save

    await VentaService.registrar_ticket(
        sesion, "v", TicketCreate(dnicliente="99999001S", lineas=[LineaTicket(codigo=codigo, cantidad=3)]))

    venta, stock = (Sobre.model_validate(s) for s in _sobres(sesion))
    assert VentaRegistrada.model_validate(venta.data).venta_id == 7
    assert venta.ticket_id is not None
    datos = StockCambiado.model_validate(stock.data)
    assert (datos.cantidad_anterior, datos.cantidad_nueva, datos.motivo) == (50, 47, "venta")


async def test_stock_changed_de_updateitem_valida_con_el_worker(sesion, repos):
    from app.schemas.articulo_schema import ArticuloUpdate
    from app.services.articulo_service import ArticuloService

    await ArticuloService.update_item(
        sesion, ArticuloUpdate(codigo="8470001234567", cantidad=7, precio=12.95), "j", "1.1.1.1"
    )

    motivos = [StockCambiado.model_validate(Sobre.model_validate(s).data).motivo for s in _sobres(sesion)]
    assert motivos == ["ajuste"]


async def test_los_article_star_tienen_un_sobre_valido_para_el_worker(sesion, repos):
    from app.schemas.articulo_schema import ArticuloCreate, ArticuloUpdate
    from app.services.articulo_service import ArticuloService

    await ArticuloService.insertar_articulo(
        sesion, ArticuloCreate(nombre="X", categoria="Y", precio=1.0, cantidad=2), "j", "1.1.1.1"
    )
    await ArticuloService.update_item(
        sesion, ArticuloUpdate(codigo="8470001234567", cantidad=50, precio=1.0), "j", "1.1.1.1"
    )
    await ArticuloService.link_aemps(sesion, 1, "67031", "Kern", "j", "1.1.1.1")
    await ArticuloService.delete_articulo_by_id(sesion, 1, "j", "1.1.1.1")

    tipos = [Sobre.model_validate(s).event_type for s in _sobres(sesion)]
    assert tipos == ["article.created", "article.updated", "article.aemps_linked", "article.retired"]
