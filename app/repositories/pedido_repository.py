# app/repositories/pedido_repository.py
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.articulo_model import Articulos
from app.models.pedido_model import Pedido
from app.models.venta_model import Ventas
from app.models.venta_perdida_model import VentaPerdida


class PedidoRepository:

    @staticmethod
    async def find_all(session: AsyncSession) -> Sequence[Pedido]:
        return (await session.execute(select(Pedido).order_by(Pedido.id.desc()))).scalars().all()

    @staticmethod
    async def find_by_id(session: AsyncSession, id: int) -> Optional[Pedido]:
        return await session.get(Pedido, id)

    @staticmethod
    async def demanda(session: AsyncSession, dias: int) -> Sequence[tuple[Articulos, int, int]]:
        """(articulo, vendidas, perdidas) de los ultimos dias, solo los que alguien quiso.

        Dos subconsultas y no dos JOIN: unidas directamente, cada venta se
        repetiria por cada venta perdida del mismo articulo y las sumas saldrian
        multiplicadas. Las ventas canceladas ya no estan en 'ventas'.
        """
        desde = datetime.now() - timedelta(days=dias)
        vendidas = (
            select(Ventas.codigo, func.sum(Ventas.cantidad).label("n"))
            .where(Ventas.fecha > desde.date())
            .group_by(Ventas.codigo).subquery()
        )
        perdidas = (
            select(VentaPerdida.codigo, func.sum(VentaPerdida.pedidas).label("n"))
            .where(VentaPerdida.creada_en > desde.astimezone())
            .group_by(VentaPerdida.codigo).subquery()
        )
        v, p = func.coalesce(vendidas.c.n, 0), func.coalesce(perdidas.c.n, 0)
        stmt = (
            select(Articulos, v, p)
            .outerjoin(vendidas, vendidas.c.codigo == Articulos.codigo)
            .outerjoin(perdidas, perdidas.c.codigo == Articulos.codigo)
            .where(Articulos.enabled.is_(True), v + p > 0)
            .order_by(Articulos.codigo)
        )
        return (await session.execute(stmt)).tuples().all()

    @staticmethod
    async def proponer(session: AsyncSession, **datos) -> Optional[Pedido]:
        """Crea el pedido, o None si ese articulo ya tiene uno abierto.

        Lo decide Postgres con el indice pedidos_uno_abierto, en la misma
        sentencia: dos calculos a la vez no pueden crear dos.

        La condicion va escrita como texto, IGUAL que en el indice, y no con
        Pedido.estado.in_(...): eso la manda como parametros, y a la sexta vez
        que se repite la sentencia Postgres deja de mirar sus valores, no
        reconoce el indice y falla (InvalidColumnReferenceError).
        """
        stmt = (
            insert(Pedido).values(**datos)
            .on_conflict_do_nothing(
                index_elements=[Pedido.codigo],
                index_where=text("estado IN ('propuesto', 'aprobado', 'enviado')"),
            )
            .returning(Pedido)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def decidir(session: AsyncSession, id: int, estado: str, username: str) -> Optional[Pedido]:
        """Pasa de 'propuesto' a otro estado, o None si ya no estaba propuesto.

        Mirar y cambiar en UNA sentencia: con un SELECT y luego un UPDATE, dos
        personas podrian aprobar y rechazar a la vez el mismo pedido.
        """
        stmt = (
            update(Pedido)
            .where(Pedido.id == id, Pedido.estado == "propuesto")
            .values(estado=estado, decidido_por=username, decidido_en=func.now())
            .returning(Pedido)
        )
        return (await session.execute(stmt)).scalar_one_or_none()
