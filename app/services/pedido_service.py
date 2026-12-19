# app/services/pedido_service.py
#
# NUEVO (2026-12-19). Que pedir al proveedor, y quien lo aprueba. La cantidad la
# pone una formula, no una IA: tiene que salir siempre la misma con los mismos
# datos, y poder comprobarse a mano.
from collections.abc import Sequence
from math import ceil
from typing import NoReturn, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.custom import EstadoNoPermitidoException, ResourceNotFoundException
from app.models.pedido_model import Pedido
from app.repositories.articulo_repository import ArticuloRepository
from app.repositories.pedido_repository import PedidoRepository
from app.services.articulo_service import ArticuloService

DIAS_MIRADOS = 28       # cuatro semanas enteras: todos los dias de la semana pesan igual
DIAS_AVISO = 7          # se pide cuando queda para una semana o menos
DIAS_COBERTURA = 21     # y se pide hasta tener para tres


def cantidad_a_pedir(stock: int, vendidas: int, perdidas: int) -> Optional[int]:
    """Cuantas unidades pedir, o None si no hace falta.

    Las perdidas cuentan como demanda: alguien las quiso comprar. Se multiplica
    antes de dividir para no arrastrar decimales.
    """
    demanda = vendidas + perdidas
    if stock * DIAS_MIRADOS > demanda * DIAS_AVISO:
        return None
    falta = ceil(demanda * DIAS_COBERTURA / DIAS_MIRADOS) - stock
    return falta if falta > 0 else None


class PedidoService:

    @staticmethod
    async def get_all(session: AsyncSession) -> Sequence[Pedido]:
        return await PedidoRepository.find_all(session)

    @staticmethod
    async def proponer(session: AsyncSession) -> list[Pedido]:
        """Crea un pedido propuesto por cada articulo que lo necesite.

        Se puede llamar las veces que sea: el que ya tiene un pedido abierto se
        salta.

        Un commit por pedido, y no uno al final: crear el pedido bloquea la fila
        de su articulo, y con un solo commit las ventas esperarian a que acabara
        el calculo entero.
        """
        nuevos = []
        for articulo, vendidas, perdidas in await PedidoRepository.demanda(session, DIAS_MIRADOS):
            cantidad = cantidad_a_pedir(articulo.cantidad, vendidas, perdidas)
            if cantidad is None:
                continue
            pedido = await PedidoRepository.proponer(
                session, codigo=articulo.codigo, nombre=articulo.nombre, cantidad=cantidad,
                stock=articulo.cantidad, vendidas=vendidas, perdidas=perdidas,
            )
            await session.commit()
            if pedido is not None:
                nuevos.append(pedido)
        return nuevos

    @staticmethod
    async def aprobar(session: AsyncSession, id: int, username: str) -> Pedido:
        return await PedidoService._decidir(session, id, "aprobado", username)

    @staticmethod
    async def rechazar(session: AsyncSession, id: int, username: str) -> Pedido:
        return await PedidoService._decidir(session, id, "rechazado", username)

    @staticmethod
    async def _decidir(session: AsyncSession, id: int, estado: str, username: str) -> Pedido:
        pedido = await PedidoRepository.decidir(session, id, estado, username)
        if pedido is None:
            await PedidoService._explicar(session, id)
        await session.commit()
        return pedido

    @staticmethod
    async def recibir(session: AsyncSession, id: int, username: str, client_ip: str = "unknown") -> Pedido:
        """Ha llegado la mercancia: sube el stock. Todo en un commit, o nada."""
        pedido = await PedidoRepository.marcar_recibido(session, id)
        if pedido is None:
            await PedidoService._explicar(session, id)

        # Incluso retirados: la caja ha llegado igual, aunque el articulo ya no se venda.
        articulo = await ArticuloRepository.find_by_codigo_incluso_retirados(session, pedido.codigo)
        # Se vuelve a leer con la fila bloqueada (FOR UPDATE): una venta a la vez
        # espera, y ninguna de las dos pisa el stock de la otra.
        await session.refresh(articulo, with_for_update=True)
        anterior = articulo.cantidad
        articulo.cantidad += pedido.cantidad
        ArticuloService._evento_stock(session, articulo, anterior, "reposicion", username, client_ip)
        await session.commit()
        return pedido

    @staticmethod
    async def _explicar(session: AsyncSession, id: int) -> NoReturn:
        """Por que no se ha podido cambiar el pedido: 404 si no existe, 409 si no toca."""
        actual = await PedidoRepository.find_by_id(session, id)
        if actual is None:
            raise ResourceNotFoundException(f"Pedido no encontrado: {id}")
        raise EstadoNoPermitidoException(f"El pedido {id} está {actual.estado}")
