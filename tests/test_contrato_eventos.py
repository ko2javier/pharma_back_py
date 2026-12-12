# tests/test_contrato_eventos.py
#
# Lo que pharma escribe en la outbox tiene que pasar por los modelos Pydantic
# del worker que lo va a leer. Los modelos de abajo son una COPIA de
# pharma_events_worker_py/app/eventos.py (solo lo que necesita sale.registered)
# y hay que mantenerlos en sincronia a mano: si el worker cambia, cambia aqui.
import json
from decimal import Decimal
from typing import Any, Literal
from unittest.mock import MagicMock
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
