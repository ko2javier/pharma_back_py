# tests/test_outbox_relay.py
#
# NIVEL 1 del relay de la outbox: sesion y productor FALSOS. Lo que se prueba
# aqui es la logica (orden, que se marca y cuando, que el bucle no muere).
# Lo que solo dicen Postgres y Kafka de verdad esta en tests/integration.
import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

import app.main as main_mod
from app.services import outbox_relay
from app.services.outbox_relay import bucle_relay, enviar_pendientes


def fila(id_: int, clave: str = "A1") -> SimpleNamespace:
    return SimpleNamespace(
        id=id_, clave=clave, enviado_en=None,
        sobre={"event_id": str(uuid.uuid4()), "n": id_},
    )


class SesionFalsa:
    """Hace de AsyncSession y de su sessionmaker a la vez."""

    def __init__(self, filas):
        self.filas = filas
        self.consultas = []
        self.commits = 0

    def __call__(self):  # sessionmaker()
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, consulta):
        self.consultas.append(consulta)
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: self.filas), rowcount=0)

    async def commit(self):
        self.commits += 1


class ProductorFalso:
    def __init__(self, fallar_en: int | None = None, filas=()):
        self.enviados = []
        self.filas = filas
        self.marcada_al_enviar = []  # ¿la fila ya llevaba enviado_en al salir su mensaje?
        self.fallar_en = fallar_en  # numero de envio (1, 2...) que revienta

    async def send_and_wait(self, topic, key, value):
        if self.fallar_en == len(self.enviados) + 1:
            raise ConnectionError("kafka caido")
        if self.filas:
            self.marcada_al_enviar.append(self.filas[len(self.enviados)].enviado_en is not None)
        self.enviados.append((topic, key, value))

    async def start(self): ...

    async def stop(self): ...


async def test_envia_en_orden_con_clave_y_json_y_marca_enviado():
    filas = [fila(1, "A"), fila(2, "B"), fila(3, "A")]
    sesion, productor = SesionFalsa(filas), ProductorFalso(filas=filas)

    n = await enviar_pendientes(sesion, productor, "pharma.events")

    assert n == 3
    assert [e[1] for e in productor.enviados] == [b"A", b"B", b"A"]
    assert [json.loads(e[2])["n"] for e in productor.enviados] == [1, 2, 3]
    assert all(e[0] == "pharma.events" for e in productor.enviados)
    assert all(f.enviado_en is not None for f in filas)
    assert sesion.commits == 1
    # Se marca DESPUES de que Kafka confirme, nunca antes de enviar.
    assert productor.marcada_al_enviar == [False, False, False]


async def test_la_consulta_ordena_por_id_y_bloquea_saltando_bloqueadas():
    sesion = SesionFalsa([])
    await enviar_pendientes(sesion, ProductorFalso(), "t")
    sql = str(sesion.consultas[0].compile(dialect=postgresql.dialect()))
    assert "ORDER BY outbox.id" in sql
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "enviado_en IS NULL" in sql


async def test_si_kafka_falla_no_se_marca_nada_ni_se_confirma():
    filas = [fila(1), fila(2), fila(3)]
    sesion, productor = SesionFalsa(filas), ProductorFalso(fallar_en=2, filas=filas)

    with pytest.raises(ConnectionError):
        await enviar_pendientes(sesion, productor, "t")

    # Sin commit no queda nada marcado en la base (el rollback lo deshace; la fila 1
    # si se marco en memoria, pero esa sesion se descarta).
    assert sesion.commits == 0
    assert filas[2].enviado_en is None  # la que ni se intento
    assert filas[1].enviado_en is None  # la que fallo


# ── El bucle ────────────────────────────────────────────────────────────

def dormir_que_anota(esperas, cortar_tras):
    """Un 'sleep' falso: anota cuanto pidio dormir y, tras N esperas, cancela
    el bucle (CancelledError es lo unico que el bucle deja salir)."""
    async def dormir(s):
        esperas.append(s)
        if len(esperas) >= cortar_tras:
            raise asyncio.CancelledError
    return dormir


async def _nada(*a, **k):
    return 0


async def test_el_bucle_hace_backoff_1_2_4_hasta_30_y_no_muere(monkeypatch):
    async def siempre_falla(*a, **k):
        raise ConnectionError("kafka caido")
    monkeypatch.setattr(outbox_relay, "enviar_pendientes", siempre_falla)
    esperas = []

    with pytest.raises(asyncio.CancelledError):
        await bucle_relay(None, "x:1", "t", 2, crear_productor=lambda b: ProductorFalso(),
                          dormir=dormir_que_anota(esperas, 8))

    assert esperas == [1, 2, 4, 8, 16, 30, 30, 30]


async def test_el_bucle_reintenta_arrancar_el_productor_y_luego_funciona(monkeypatch):
    intentos = []

    class Productor(ProductorFalso):
        async def start(self):
            intentos.append(1)
            if len(intentos) < 3:
                raise ConnectionError("sin broker")

    monkeypatch.setattr(outbox_relay, "enviar_pendientes", _nada)
    monkeypatch.setattr(outbox_relay, "purgar_enviados", _nada)
    esperas = []

    with pytest.raises(asyncio.CancelledError):
        await bucle_relay(None, "x:1", "t", 2, crear_productor=lambda b: Productor(),
                          dormir=dormir_que_anota(esperas, 3))

    assert len(intentos) == 3          # dos fallos y el tercero arranca
    assert esperas == [1, 2, 2]        # 1 s, 2 s y luego el descanso normal


async def test_sin_nada_pendiente_duerme_el_intervalo_y_con_pendientes_no(monkeypatch):
    respuestas = iter([5, 0])  # un lote enviado, luego vacio

    async def enviar(*a, **k):
        return next(respuestas)

    monkeypatch.setattr(outbox_relay, "enviar_pendientes", enviar)
    monkeypatch.setattr(outbox_relay, "purgar_enviados", _nada)
    esperas = []

    with pytest.raises(asyncio.CancelledError):
        await bucle_relay(None, "x:1", "t", 2, crear_productor=lambda b: ProductorFalso(),
                          dormir=dormir_que_anota(esperas, 1))

    assert esperas == [2]  # solo durmio tras el lote vacio


async def test_al_cancelar_cierra_el_productor(monkeypatch):
    productor = ProductorFalso()
    paradas = []

    async def stop():
        paradas.append(1)
    productor.stop = stop
    monkeypatch.setattr(outbox_relay, "enviar_pendientes", _nada)
    monkeypatch.setattr(outbox_relay, "purgar_enviados", _nada)

    with pytest.raises(asyncio.CancelledError):
        await bucle_relay(None, "x:1", "t", 2, crear_productor=lambda b: productor,
                          dormir=dormir_que_anota([], 1))
    assert paradas == [1]


# ── El lifespan ─────────────────────────────────────────────────────────

async def _lifespan_con(monkeypatch, bootstrap):
    lanzado = []

    async def falso(*a, **k):
        lanzado.append(a)
        await asyncio.sleep(3600)

    monkeypatch.setattr(main_mod, "bucle_relay", falso)
    monkeypatch.setattr(main_mod.settings, "kafka_bootstrap", bootstrap)
    async with main_mod.lifespan(main_mod.app):
        await asyncio.sleep(0)  # deja arrancar la tarea
    return lanzado


async def test_lifespan_sin_kafka_bootstrap_no_arranca_el_bucle(monkeypatch):
    assert await _lifespan_con(monkeypatch, "") == []


async def test_lifespan_con_kafka_bootstrap_arranca_y_cancela_el_bucle(monkeypatch):
    lanzado = await _lifespan_con(monkeypatch, "kafka:9092")
    assert len(lanzado) == 1 and lanzado[0][1] == "kafka:9092"
    # Al salir del lifespan la tarea queda cancelada: no hay tareas colgadas.
    colgadas = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert colgadas == []
