# tests/integration/conftest.py
#
# El nivel 3 de ESTRUCTURA §9: el @SpringBootTest + Testcontainers de Java.
# Lo que aqui se prueba es lo que solo una base de verdad puede decir: las
# cascadas, los NOT NULL, la collation, el decimal. Desde el 2026-11-28 es un
# Postgres, el mismo 18.7 que el de produccion; hasta entonces era MySQL 8.0 y
# 8.4, las versiones de Aiven. La version MySQL de este fichero esta en git.
# Contra la sesion falsa de tests/conftest.py todo eso pasa en verde aunque
# este roto.
#
# Este fichero HEREDA el de tests/ (pytest los encadena por carpetas) y
# sustituye una sola fixture: 'sesion'. Al llamarse igual, la de aqui tapa a
# la de arriba SOLO para los tests de esta carpeta -- los 195 siguen con su
# AsyncMock. Las demas (client, log, autenticar, limpiar_overrides) se heredan
# tal cual: 'log' sigue mockeado, porque el activity_log no es lo que se prueba.
import asyncio
import socket
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from app.core.database import get_db
from app.main import app

# Ryuk, apagado SOLO en Windows. Ryuk es un contenedor auxiliar que
# testcontainers arranca para borrar los demas si el proceso de Python muere
# de golpe. En Docker Desktop falla al arrancar, medido el 2026-10-13:
#     ConnectionError: Port mapping for container ... and port 8080 is not available
# DockerClient.port() pregunta UNA vez por el puerto, sin reintentar, justo
# despues de arrancar Ryuk, y Docker Desktop todavia no lo ha publicado. El
# reintento choca luego con el nombre del primer Ryuk (409 Conflict).
# La base no tiene el problema: a ella se le pregunta despues de esperar a que
# responda.
#
# Lo que se pierde: si se mata pytest a lo bruto (cerrar PyCharm a mitad de
# la bateria), el Postgres se queda vivo. Se ve y se borra con
#     docker ps --filter "ancestor=postgres:18.7-alpine"   /   docker rm -f <id>
# En un final normal, o con Ctrl+C, lo para el finally de la fixture 'postgres'.
# En la CI (Linux) Ryuk sigue encendido.
if sys.platform == "win32":
    testcontainers_config.ryuk_disabled = True

_AQUI = Path(__file__).parent
_ESQUEMA = _AQUI.parent / "schema.sql"
_BD = "pharma"

# La MISMA etiqueta que el servicio postgres de server-infrastructure. Si
# produccion sube de version, se sube aqui en el mismo cambio: probar contra
# otra version es probar otra base (la collation no determinista con LIKE,
# por ejemplo, solo existe desde Postgres 18).
#
# ANTES (hasta el 2026-11-28): _IMAGENES = ["mysql:8.0.45", "mysql:8.4"], la
# version de Aiven y la que iba a llegar. Se deja como lista para poder volver
# a correr la bateria en dos versiones el dia que toque una subida.
_IMAGENES = ["postgres:18.7-alpine"]

# Todas las tablas. Solo se usa para vaciarlas entre test y test.
_TABLAS = ["ventas", "authorities", "ventas_canceladas", "activity_log", "outbox",
           "ventas_perdidas", "pedidos", "articulos", "users"]


# -------------------------------------------------------------------------
# 0. Marcar como 'integration' todo lo que hay en esta carpeta
# -------------------------------------------------------------------------
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Pone @pytest.mark.integration a cada test de tests/integration.

    Asi no depende de acordarse de escribir 'pytestmark' en cada fichero
    nuevo: uno que se olvidara correria con el 'pytest' a secas y tumbaria
    la CI, que no tiene Docker.

    tryfirst=True no es decorativo: el filtro de -m "not integration" (el
    addopts de pytest.ini) se aplica en ESTE MISMO hook, dentro del plugin de
    marcas de pytest. Si el marcador se pusiera despues, el filtro ya habria
    pasado y no deseleccionaria nada.
    """
    for item in items:
        if _AQUI in Path(item.fspath).parents:
            item.add_marker(pytest.mark.integration)


# -------------------------------------------------------------------------
# 1. El bucle de eventos: el mismo que en produccion
# -------------------------------------------------------------------------
def pytest_asyncio_loop_factories(config, item):
    """SelectorEventLoop para los tests de esta carpeta, en cualquier sistema.

    Medido: pytest-asyncio en Windows crea un ProactorEventLoop. Es el bucle
    con el que aiomysql + TLS reventaba contra Aiven (OperationalError 2003 /
    WinError 87), y por eso el CMD del Dockerfile lleva
    --loop asyncio:SelectorEventLoop. Aqui no hay TLS, pero si los tests
    corren en otro bucle que la app, prueban otra cosa.

    Se hace con este hook y NO sobrescribiendo la fixture event_loop_policy:
    eso pytest-asyncio 1.4 ya lo marca como deprecated, y
    WindowsSelectorEventLoopPolicy desaparece en Python 3.16.

    INCORRECTO (lo que habia hasta el 2026-10-17, y tumbo el estreno del job
    de integracion en la CI):
        if sys.platform == "win32":
            return {"selector": asyncio.SelectorEventLoop}
        return None
    La idea era "en Linux ya es el Selector por defecto, asi que no toco
    nada". Pero el contrato del hook no admite None: en cuanto ESTA
    implementado tiene que devolver un mapa no vacio, y si no,
    _collect_hook_loop_factories (plugin.py:262) corta la recogida entera con
        pytest.UsageError: pytest_asyncio_loop_factories must return a
        non-empty mapping of factory names to callables.
    En Windows nunca se vio, porque alli se entraba siempre por el if.

    Sin condicional es ademas mas honesto, porque asyncio.SelectorEventLoop ya
    resuelve a la clase correcta en cada sistema (comprobado en los dos):
        Windows -> _WindowsSelectorEventLoop   (el defecto seria Proactor)
        Linux   -> _UnixSelectorEventLoop      (que YA es el defecto)
    Asi que en Linux esto no cambia de bucle, solo cumple el contrato.
    """
    return {"selector": asyncio.SelectorEventLoop}


# -------------------------------------------------------------------------
# 2. El contenedor: uno por version, para toda la sesion
# -------------------------------------------------------------------------
@pytest.fixture(scope="session", params=_IMAGENES)
def postgres(request) -> Iterator[PostgresContainer]:
    """Arranca un Postgres en Docker y le carga tests/schema.sql.

    Ambito de SESION: arrancar la base cuesta segundos, una vez por version y
    no una por test. Es sincrona a proposito -- testcontainers habla con
    Docker sin async --, asi que no choca con asyncio_default_fixture_loop_scope
    = function del pytest.ini.

    driver=None: testcontainers da por defecto URLs de psycopg2, que no esta
    instalado. La URL async se monta a mano en la fixture 'engine'. Para saber
    si la base esta lista no necesita driver: ejecuta psql DENTRO del
    contenedor.

    ANTES (MySQL): el esquema se cargaba sentencia a sentencia con PyMySQL,
    troceando el fichero por ';'. Aqui no hace falta trocear: asyncpg manda el
    fichero entero por el protocolo simple de Postgres, que admite varias
    sentencias en una llamada. Y sigue sin usarse seed= / initdb.d, por la
    misma carrera con el entrypoint que habia en MySQL.
    """
    contenedor = PostgresContainer(request.param, dbname=_BD, driver=None)
    contenedor.start()
    try:
        asyncio.run(_cargar_esquema(contenedor))
        yield contenedor
    finally:
        contenedor.stop()


async def _cargar_esquema(contenedor: PostgresContainer) -> None:
    conexion = await asyncpg.connect(
        host=contenedor.get_container_host_ip(),
        port=int(contenedor.get_exposed_port(5432)),
        user=contenedor.username,
        password=contenedor.password,
        database=_BD,
    )
    try:
        await conexion.execute(_ESQUEMA.read_text(encoding="utf-8"))
    finally:
        await conexion.close()


# -------------------------------------------------------------------------
# 3. El engine: uno por test, contra el contenedor
# -------------------------------------------------------------------------
@pytest.fixture
async def engine(postgres: PostgresContainer) -> AsyncIterator[AsyncEngine]:
    """El engine de la app, pero apuntando al contenedor. Vacia las tablas.

    Por test y no por sesion: un engine async queda atado al bucle de
    eventos en el que abre sus conexiones, y aqui cada test tiene el suyo
    (pytest.ini). NullPool para que no sobreviva ninguna conexion de un test
    al siguiente.

    Se VACIA antes de cada test en vez de envolverlo en una transaccion con
    rollback: los services hacen commit() de verdad, y hay comportamientos
    (el DEFAULT CURRENT_TIMESTAMP, el bloqueo optimista con dos sesiones) que
    solo se ven con datos confirmados.

    ANTES (MySQL): SET FOREIGN_KEY_CHECKS = 0, un TRUNCATE por tabla y
    FOREIGN_KEY_CHECKS = 1. En Postgres es UNA sentencia: TRUNCATE de las seis
    a la vez no choca con sus propias FK, y RESTART IDENTITY reinicia los id
    como hacia el TRUNCATE de MySQL con el AUTO_INCREMENT.

    El dispose() del final es el que pedia ESTRUCTURA §9: sin el, el driver
    suelta "RuntimeError: Event loop is closed" desde el __del__ de la
    conexion cuando el bucle del test ya se cerro.
    """
    url = (
        f"postgresql+asyncpg://{postgres.username}:{postgres.password}"
        f"@{postgres.get_container_host_ip()}:{postgres.get_exposed_port(5432)}/{_BD}"
    )
    motor = create_async_engine(url, poolclass=NullPool)
    async with motor.begin() as conexion:
        await conexion.execute(text(f"TRUNCATE {', '.join(_TABLAS)} RESTART IDENTITY"))
    try:
        yield motor
    finally:
        await motor.dispose()


# -------------------------------------------------------------------------
# 4. La sesion: la REAL, tapando a la falsa de tests/conftest.py
# -------------------------------------------------------------------------
@pytest.fixture(autouse=True)
async def sesion(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Sustituye a la 'sesion' de tests/conftest.py en esta carpeta.

    Dos cosas distintas, como en produccion:
      * La sesion que recibe el TEST, para preparar datos y comprobar como
        quedo la base despues.
      * get_db, sustituido por un generador que abre una sesion NUEVA por
        peticion, como el get_db real. Si la peticion usara la misma sesion
        que el test, el test veria los objetos en memoria y no lo que de
        verdad se escribio en la base.

    Mismas opciones que AsyncSessionLocal (core/database.py):
    autoflush=False y expire_on_commit=False. Con otras, los tests probarian
    una sesion que no es la de la app.
    """
    fabrica = async_sessionmaker(
        bind=engine, class_=AsyncSession, autoflush=False, expire_on_commit=False
    )

    async def _get_db_contenedor() -> AsyncIterator[AsyncSession]:
        async with fabrica() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db_contenedor
    async with fabrica() as s:
        yield s


# -------------------------------------------------------------------------
# 5. Kafka: la MISMA imagen que el VPS, un broker para toda la sesion
# -------------------------------------------------------------------------
# Copiado de pharma_events_worker_py/tests/conftest.py (alli esta el porque
# largo). No se usa el KafkaContainer de testcontainers: esta hecho para la
# imagen de Confluent y aqui se prueba con apache/kafka:3.7.0.
def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def kafka() -> Iterator[str]:
    """Devuelve el bootstrap server ("localhost:PUERTO").

    El truco del puerto: Kafka contesta al cliente "buscame en <advertised>".
    Con un puerto aleatorio de Docker el broker anunciaria uno que no existe
    fuera. Asi que se elige un puerto libre ANTES y se usa el mismo dentro y
    fuera del contenedor.
    """
    puerto = _puerto_libre()
    contenedor = (
        DockerContainer("apache/kafka:3.7.0")
        .with_bind_ports(puerto, puerto)
        .with_env("KAFKA_NODE_ID", "1")
        .with_env("KAFKA_PROCESS_ROLES", "broker,controller")
        .with_env("KAFKA_LISTENERS", f"PLAINTEXT://0.0.0.0:{puerto},CONTROLLER://0.0.0.0:9093")
        .with_env("KAFKA_ADVERTISED_LISTENERS", f"PLAINTEXT://localhost:{puerto}")
        .with_env("KAFKA_CONTROLLER_LISTENER_NAMES", "CONTROLLER")
        .with_env("KAFKA_LISTENER_SECURITY_PROTOCOL_MAP", "PLAINTEXT:PLAINTEXT,CONTROLLER:PLAINTEXT")
        .with_env("KAFKA_CONTROLLER_QUORUM_VOTERS", "1@localhost:9093")
        .with_env("KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR", "1")
        .with_env("KAFKA_AUTO_CREATE_TOPICS_ENABLE", "true")
        .with_env("KAFKA_NUM_PARTITIONS", "3")
        .with_env("KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS", "0")
        .waiting_for(LogMessageWaitStrategy("Kafka Server started").with_startup_timeout(90))
    )
    contenedor.start()
    try:
        yield f"localhost:{puerto}"
    finally:
        contenedor.stop()
