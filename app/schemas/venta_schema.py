# app/schemas/venta_schema.py
from datetime import date, time
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class VentaCreate(BaseModel):
    """← VentaDTO.java — cuerpo de POST /ventas/registrar y de /ventas/registrar/list.

    No lleva fecha, hora ni username: los pone el servidor (la fecha/hora del sistema
    y el usuario autenticado del token), igual que hace VentaService.
    """

    dnicliente: str = Field(examples=["12345678A"])
    nameproducto: str = Field(examples=["Ibuprofeno 600mg"])
    cantidad: int = Field(examples=[2])
    importe: float = Field(examples=[25.90], description="Importe total de la venta (EUR)")
    codigo: str = Field(examples=["8470001234567"])


class LineaTicket(BaseModel):
    """Una linea del ticket: que articulo y cuantas unidades.

    Ni nombre ni importe, a diferencia de VentaCreate: los pone el servidor
    desde la tabla articulos. Si el importe lo mandara el cliente, bastaria
    con editar la peticion para comprar por 0 euros.
    """

    codigo: str = Field(examples=["8470001234567"])
    cantidad: int = Field(gt=0, examples=[2])


class TicketCreate(BaseModel):
    """Cuerpo de POST /ventas/ticket. NUEVO (2026-12-19), no existe en el Java."""

    # 20 es el ancho de la columna ventas.dnicliente: mas largo, 422 y no un 500.
    dnicliente: str = Field(min_length=1, max_length=20, examples=["99999001S"])
    lineas: list[LineaTicket] = Field(min_length=1)


class VentaOut(BaseModel):
    """Respuesta de los endpoints de /ventas.

    'username' es el nombre del atributo Python; la columna se llama id_username,
    pero el JSON que veia el frontend siempre fue "username" (Jackson serializa el
    campo Java, no la columna). Se mantiene igual.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    fecha: date
    hora: time
    username: str
    dnicliente: str
    # ANTES (hasta el 2026-11-28): nameproducto: str
    # La columna admite NULL (ventas del Java). Con str obligatorio, UNA venta
    # sin nombre tumbaba GET /ventas/all entero con un 500 al serializar --
    # justo la pantalla desde la que se cancela, que desde el 28/11 si sabe
    # cancelarla (usa el nombre del articulo). Lo encontro el revisor.
    nameproducto: Optional[str] = None
    cantidad: int
    importe: float
    codigo: str
