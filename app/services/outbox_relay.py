# app/services/outbox_relay.py
# El "cartero" del patron outbox: lee de la tabla outbox los eventos que aun no
# se han enviado y los manda a Kafka. Corre dentro del proceso de la API (se
# arranca en el lifespan de main.py), asi que hay UN solo bucle.
#
# Idea en una linea: la venta y su evento se guardan juntos en Postgres (3a);
# este bucle, aparte, los lleva a Kafka. Si Kafka esta caido la venta funciona
# igual y los eventos esperan en la tabla.
import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta

from aiokafka import AIOKafkaProducer
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.outbox_model import Outbox

log = logging.getLogger(__name__)

LOTE = 100                      # filas por vuelta: ni una query gigante ni una por evento
ESPERA_MAXIMA_S = 30            # tope del backoff tras un error
CADA_CUANTO_PURGAR_S = 3600     # la limpieza se hace una vez por hora
DIAS_DE_GUARDA = 7              # las filas ya enviadas se conservan 7 dias


async def enviar_pendientes(
        sessionmaker: async_sessionmaker,
        producer: AIOKafkaProducer,
        topic: str,
        lote: int = LOTE,
) -> int:
    """Envia a Kafka las filas pendientes, en orden de id. Devuelve cuantas envio."""
    async with sessionmaker() as session:
        # ORDER BY id: Kafka solo garantiza orden dentro de una clave, y el orden
        # en que enviamos es el orden en que se vendio.
        # FOR UPDATE SKIP LOCKED: si por error hubiera dos bucles, cada uno coge
        # filas distintas en vez de enviar las mismas dos veces.
        consulta = (
            select(Outbox)
            .where(Outbox.enviado_en.is_(None))
            .order_by(Outbox.id)
            .limit(lote)
            .with_for_update(skip_locked=True)
        )
        filas = (await session.execute(consulta)).scalars().all()

        for fila in filas:
            # Se espera la confirmacion de Kafka (acks=all) ANTES de marcar la fila.
            # Si falla, la excepcion sale de aqui, no hay commit y el rollback deja
            # todas las filas pendientes.
            await producer.send_and_wait(
                topic,
                key=fila.clave.encode(),
                value=json.dumps(fila.sobre).encode(),
            )
            fila.enviado_en = func.now()

        # El commit va DESPUES de enviar. El precio: si Kafka falla a mitad del lote,
        # o la API muere entre el ultimo envio y este commit, los mensajes que ya
        # salieron se reenviaran (mismo event_id: el worker los ignora). Un duplicado
        # es inofensivo; un evento perdido no. Hacerlo al reves (marcar y luego
        # enviar) perderia eventos.
        await session.commit()
        return len(filas)


async def purgar_enviados(sessionmaker: async_sessionmaker, dias: int = DIAS_DE_GUARDA) -> int:
    """Borra las filas ya enviadas hace mas de `dias` dias. Las pendientes no se tocan."""
    async with sessionmaker() as session:
        resultado = await session.execute(
            delete(Outbox).where(Outbox.enviado_en < func.now() - timedelta(days=dias))
        )
        await session.commit()
        return resultado.rowcount


def _crear_productor(bootstrap: str) -> AIOKafkaProducer:
    # acks="all": send_and_wait solo vuelve cuando el broker ha guardado el mensaje.
    return AIOKafkaProducer(bootstrap_servers=bootstrap, acks="all")


async def bucle_relay(
        sessionmaker: async_sessionmaker,
        bootstrap: str,
        topic: str,
        intervalo_s: float,
        crear_productor: Callable[[str], AIOKafkaProducer] = _crear_productor,
        dormir=asyncio.sleep,
) -> None:
    """Corre para siempre. Solo termina cuando lo cancelan (al apagar la API)."""
    producer = None
    fallos_seguidos = 0
    ultima_purga = None
    try:
        while True:
            try:
                # El productor se arranca aqui dentro y no en el lifespan: si Kafka esta
                # caido al arrancar, la API arranca igual y esto reintenta con backoff.
                if producer is None:
                    nuevo = crear_productor(bootstrap)
                    try:
                        await nuevo.start()
                    except BaseException:
                        await nuevo.stop()  # soltar lo que start() dejara a medias
                        raise
                    producer = nuevo

                enviadas = await enviar_pendientes(sessionmaker, producer, topic)

                if ultima_purga is None or time.monotonic() - ultima_purga >= CADA_CUANTO_PURGAR_S:
                    await purgar_enviados(sessionmaker)
                    ultima_purga = time.monotonic()

                fallos_seguidos = 0
                if enviadas == 0:
                    await dormir(intervalo_s)  # nada pendiente: descansar
                # Si envio algo, vuelve ya a mirar: puede haber mas de un lote.

            except asyncio.CancelledError:
                raise  # apagado: dejar que salga (Exception no la captura, pero asi es explicito)
            except Exception:
                # Nunca se rinde ni tumba la API: registra, espera y reintenta.
                # Espera 1, 2, 4, 8... hasta 30 s, para no martillear un Kafka caido.
                espera = min(2 ** fallos_seguidos, ESPERA_MAXIMA_S)
                fallos_seguidos += 1
                log.exception("Outbox: fallo al enviar a Kafka, reintento en %s s", espera)
                await dormir(espera)
    finally:
        if producer is not None:
            try:
                await producer.stop()
            except Exception:
                log.exception("Outbox: error al cerrar el productor")
