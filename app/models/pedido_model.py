# app/models/pedido_model.py
#
# NUEVO (2026-12-19). Un pedido al proveedor. El recorrido de 'estado' y el
# indice que impide dos pedidos abiertos del mismo articulo estan explicados en
# tests/schema.sql.
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Pedido(Base):
    __tablename__ = "pedidos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    codigo: Mapped[str] = mapped_column(String(13))
    nombre: Mapped[str] = mapped_column(String(100))
    cantidad: Mapped[int] = mapped_column(Integer)
    estado: Mapped[str] = mapped_column(String(10), server_default="propuesto")
    # Los numeros con los que se calculo
    stock: Mapped[int] = mapped_column(Integer)
    vendidas: Mapped[int] = mapped_column(Integer)
    perdidas: Mapped[int] = mapped_column(Integer)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decidido_por: Mapped[Optional[str]] = mapped_column(String(50))
    decidido_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    enviado_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    recibido_en: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
