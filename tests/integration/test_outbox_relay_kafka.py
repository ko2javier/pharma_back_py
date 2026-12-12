# tests/integration/test_outbox_relay_kafka.py
#
# El relay de la outbox con Postgres Y Kafka de verdad. Contra los falsos del
# nivel 1 todo esto pasa en verde aunque Kafka reciba otra cosa (otra clave,
# otro JSON) o aunque la fila quede marcada sin haberse enviado.
import asyncio
import json
import uuid
from collections.abc import AsyncIterator

import pytest
from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models.outbox_model import Outbox
from app.services.outbox_relay import enviar_pendientes, purgar_enviados


@pytest.fixture
def fabrica(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(bind=engine, class_=AsyncSession,
                              autoflush=False, expire_on_commit=False)


@pytest.fixture
def topic() -> str:
    # Uno por test: el broker es de toda la sesion y no se quiere leer lo del test anterior.
    return f"pharma.events.{uuid.uuid4().hex[:8]}"


@pytest.fixture
async def productor(kafka: str) -> AsyncIterator[AIOKafkaProducer]:
    p = AIOKafkaProducer(bootstrap_servers=kafka, acks="all")
    await p.start()
    try:
        yield p
    finally:
        await p.stop()


def _fila(clave: str, n: int) -> Outbox:
    event_id = uuid.uuid4()
    return Outbox(
        event_id=event_id, event_type="sale.registered", clave=clave,
        sobre={"event_id": str(event_id), "event_type": "sale.registered", "n": n},
    )


async def _insertar(fabrica, *filas: Outbox) -> None:
    async with fabrica() as s:
        s.add_all(filas)
        await s.commit()


async def _leer_topic(kafka: str, topic: str, cuantos: int):
    consumidor = AIOKafkaConsumer(topic, bootstrap_servers=kafka, group_id=None,
                                  auto_offset_reset="earliest")
    await consumidor.start()
    try:
        async def recoger():
            return [await consumidor.getone() for _ in range(cuantos)]
        return await asyncio.wait_for(recoger(), timeout=30)
    finally:
        await consumidor.stop()


async def _estado(engine: AsyncEngine) -> list[tuple[int, bool]]:
    async with engine.connect() as c:
        r = await c.execute(text("SELECT id, enviado_en IS NOT NULL FROM outbox ORDER BY id"))
        return [tuple(f) for f in r.all()]


async def test_envia_las_tres_filas_con_clave_json_y_orden_por_clave(
        fabrica, engine, productor, kafka, topic):
    filas = [_fila("A", 1), _fila("B", 2), _fila("A", 3)]
    await _insertar(fabrica, *filas)

    n = await enviar_pendientes(fabrica, productor, topic)

    assert n == 3
    mensajes = await _leer_topic(kafka, topic, 3)
    por_clave: dict[bytes, list[int]] = {}
    for m in mensajes:
        por_clave.setdefault(m.key, []).append(json.loads(m.value)["n"])
    assert por_clave == {b"A": [1, 3], b"B": [2]}      # misma clave: orden de id
    # El sobre, tal cual. Se compara como dict: jsonb de Postgres reordena las claves.
    esperados = sorted((f.sobre for f in filas), key=lambda d: d["n"])
    assert sorted((json.loads(m.value) for m in mensajes), key=lambda d: d["n"]) == esperados
    assert await _estado(engine) == [(1, True), (2, True), (3, True)]
    # Segunda pasada: ya no queda nada pendiente.
    assert await enviar_pendientes(fabrica, productor, topic) == 0


async def test_kafka_inalcanzable_deja_las_filas_pendientes_y_propaga_el_error(
        fabrica, engine, topic):
    await _insertar(fabrica, _fila("A", 1), _fila("B", 2))
    # Un productor apuntando a un puerto cerrado y sin arrancar: send_and_wait falla.
    muerto = AIOKafkaProducer(bootstrap_servers="127.0.0.1:1", acks="all",
                              request_timeout_ms=1000)

    with pytest.raises(Exception):
        await asyncio.wait_for(enviar_pendientes(fabrica, muerto, topic), timeout=30)

    assert await _estado(engine) == [(1, False), (2, False)]


async def test_purgar_borra_solo_los_enviados_hace_mas_de_siete_dias(fabrica, engine):
    await _insertar(fabrica, *[_fila("A", n) for n in range(1, 5)])
    async with engine.begin() as c:
        await c.execute(text("UPDATE outbox SET enviado_en = now() - interval '8 days' WHERE id = 1"))
        await c.execute(text("UPDATE outbox SET enviado_en = now() - interval '6 days' WHERE id = 2"))
        # id 3: pendiente, aunque es "vieja" (creado_en antiguo). id 4: pendiente.
        await c.execute(text("UPDATE outbox SET creado_en = now() - interval '30 days' WHERE id = 3"))

    borradas = await purgar_enviados(fabrica)

    assert borradas == 1
    assert await _estado(engine) == [(2, True), (3, False), (4, False)]
