# app/models/venta_perdida_model.py
#
# NUEVO (2026-12-19). Una linea de ticket que no se pudo vender por falta de
# stock. No es una venta: no lleva cliente ni importe.
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class VentaPerdida(Base):
    __tablename__ = "ventas_perdidas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    codigo: Mapped[str] = mapped_column(String(13))
    pedidas: Mapped[int] = mapped_column(Integer)
    disponibles: Mapped[int] = mapped_column(Integer)
    creada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
