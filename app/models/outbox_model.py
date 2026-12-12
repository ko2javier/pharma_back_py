# app/models/outbox_model.py
# Tabla "outbox": los eventos de negocio pendientes de enviar a Kafka.
# Se escribe en el MISMO commit que el dato de negocio (venta, etc.); un bucle
# aparte (sub-paso 3c) los envia en orden de id y marca enviado_en.
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Outbox(Base):
    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Lo crea pharma al guardar la fila: un reenvio lleva el mismo y el worker lo ignora.
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    event_type: Mapped[str] = mapped_column(String(50))
    # La clave de particion de Kafka: el codigo del articulo.
    clave: Mapped[str] = mapped_column(String(50))
    # El sobre entero, tal cual lo espera el worker.
    sobre: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # La pone Postgres (DEFAULT now()); nunca la fijamos desde Python.
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # NULL = pendiente de enviar.
    enviado_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
