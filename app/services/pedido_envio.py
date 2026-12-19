# app/services/pedido_envio.py
#
# NUEVO (2026-12-20). El bucle que manda al proveedor los pedidos aprobados.
# Corre dentro de la API, como el de la outbox (outbox_relay.py), pero es otro:
# aquel lleva a Kafka cosas que YA han pasado; este hace algo pendiente.
import asyncio
import logging

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.repositories.pedido_repository import PedidoRepository

log = logging.getLogger(__name__)

ESPERA_MAXIMA_S = 60


async def enviar_aprobados(sessionmaker: async_sessionmaker, cliente: httpx.AsyncClient, url: str) -> int:
    """Manda cada pedido aprobado y lo marca como enviado. Devuelve cuantos han fallado.

    Primero se manda y despues se marca. Si la API muere entre las dos cosas, el
    pedido sigue 'aprobado' y se vuelve a mandar: el proveedor reconoce el
    numero y no lo duplica. Al reves (marcar y mandar) se perderia.
    """
    async with sessionmaker() as session:
        pendientes = await PedidoRepository.find_aprobados(session)

    fallos = 0
    for pedido in pendientes:
        # Con la fecha ademas del id: si un dia se vacia la tabla, los id vuelven a
        # empezar, y el proveedor creeria que el PED-1 nuevo es el viejo.
        numero = f"PED-{pedido.id}-{pedido.creado_en:%Y%m%d%H%M%S}"
        try:
            # Sin sesion abierta: un proveedor lento no puede quedarse con una de
            # las tres conexiones que tiene la API.
            respuesta = await cliente.post(f"{url}/pedidos", json={
                "numero": numero, "codigo": pedido.codigo, "cantidad": pedido.cantidad})
            respuesta.raise_for_status()
            async with sessionmaker() as session:
                await PedidoRepository.marcar_enviado(session, pedido.id)
                await session.commit()
        except Exception:
            # Uno que falla no para a los demas: sigue 'aprobado' y se reintenta.
            fallos += 1
            log.exception("Pedido %s: no se ha podido enviar al proveedor", numero)
    return fallos


async def bucle_envio(sessionmaker: async_sessionmaker, cliente: httpx.AsyncClient, url: str,
                      intervalo_s: float, dormir=asyncio.sleep) -> None:
    """Corre hasta que lo cancelan, al apagar la API. Si algo falla, espera cada vez mas."""
    vueltas_malas = 0
    while True:
        try:
            fallos = await enviar_aprobados(sessionmaker, cliente, url)
        except Exception:
            fallos = 1
            log.exception("Pedidos: no se han podido leer los aprobados")
        vueltas_malas = vueltas_malas + 1 if fallos else 0
        await dormir(min(intervalo_s * 2 ** min(vueltas_malas, 10), ESPERA_MAXIMA_S))
