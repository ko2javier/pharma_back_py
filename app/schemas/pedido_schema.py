# app/schemas/pedido_schema.py
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


class PedidoOut(BaseModel):
    """Respuesta de /pedidos. stock, vendidas y perdidas explican la cantidad."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    codigo: str
    nombre: str
    cantidad: int
    estado: str
    stock: int
    vendidas: int
    perdidas: int
    creado_en: datetime
    decidido_por: Optional[str] = None
    decidido_en: Optional[datetime] = None
    enviado_en: Optional[datetime] = None
    recibido_en: Optional[datetime] = None
