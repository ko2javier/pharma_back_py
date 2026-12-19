# app/main.py
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.services.outbox_relay import bucle_relay
from app.services.pedido_envio import bucle_envio

from app.api.routes.router import api_router
from app.exceptions.handlers import register_exception_handlers

settings = get_settings()


# ── Cliente HTTP compartido (paso 12) ─────────────────────────────────────
#
# Equivale a un @Bean RestTemplate singleton con su @PostConstruct /
# @PreDestroy: lo de antes del yield se ejecuta al arrancar, lo de después al
# apagar. Un solo cliente para toda la app reutiliza las conexiones TCP+TLS
# con cima.aemps.es y con el micro de IA, como el pool de get_db pero para
# HTTP. El Java hacía new RestTemplate() en cada llamada, sin reutilizar nada.
#
# El timeout de 10 s vale para AEMPS; la llamada a la IA lo sube a 30 en
# ia_service.py. El Java no tenía ninguno.
#
# OJO PARA EL PASO 13: httpx.ASGITransport NO ejecuta el lifespan, así que en
# los tests app.state.http_client no existe. Hay que sustituir get_http_client
# con dependency_overrides (que es lo que se quiere igualmente: no llamar a
# AEMPS de verdad desde un test).
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with httpx.AsyncClient(timeout=10.0) as client:
        app.state.http_client = client

        # Outbox (3c): el bucle que lleva los eventos de la tabla a Kafka. Solo si
        # hay KAFKA_BOOTSTRAP; vacio = apagado (tests, desarrollo local).
        tareas = []
        if settings.kafka_bootstrap:
            tareas.append(asyncio.create_task(bucle_relay(
                AsyncSessionLocal,
                settings.kafka_bootstrap,
                settings.kafka_topic,
                settings.outbox_intervalo_s,
            )))
        # Pedidos (2026-12-20): el bucle que manda los aprobados al proveedor.
        if settings.proveedor_url:
            tareas.append(asyncio.create_task(bucle_envio(
                AsyncSessionLocal,
                client,
                settings.proveedor_url,
                settings.proveedor_intervalo_s,
            )))
        try:
            yield
        finally:
            for tarea in tareas:
                tarea.cancel()  # el de la outbox cierra su productor en su propio finally
            # Se espera a que acaben antes de cerrar el cliente HTTP que usan.
            await asyncio.gather(*tareas, return_exceptions=True)
    # Al salir del async with se cierran las conexiones: el @PreDestroy.


# Equivale a FpApplication.java + SwaggerConfig.java
app = FastAPI(
    title="EasyFarma API",
    description="Migración del backend farmacia-ko2 a FastAPI (Totalmente Async)",
    version="1.0.0",
    lifespan=lifespan,
    # FastAPI genera automáticamente la documentación en /docs y /openapi.json
)

# Equivale a la configuración CORS de tu SecurityConfig.java
#
#
# HECHO (era el "TODO (paso 2)"): la lista estaba escrita a mano aquí dentro,
#     allow_origins=[
#         "http://localhost:4200",
#         "https://farmacia-ko2.up.railway.app",
#         ... los seis
#     ],
# y a la vez en Settings.cors_origins. Dos copias de lo mismo: al añadir un
# dominio nuevo se cambia una y se olvida la otra. Ahora la única fuente es
# Settings, y se puede tener una lista distinta por entorno sin tocar código.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    # Los mismos que setAllowedMethods del Java (con "*" se colaba también HEAD)
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],  # setAllowedHeaders(List.of("*")) en el Java
)

app.include_router(api_router)

# Equivale a que GlobalExceptionHandler.java sea un @RestControllerAdvice: sin
# esto, cada excepción propia (ver app/exceptions/) reventaría como un 500 sin
# formato en vez del código HTTP que le corresponde.
register_exception_handlers(app)


# Un endpoint de prueba para comprobar que el servidor arranca bien
@app.get("/", tags=["Health"])
async def root():
    return {"status": "ok", "message": "EasyFarma API migrada a FastAPI funcionando"}


# ── Arranque en local ─────────────────────────────────────────────────────
#
# Equivale al main() de FpApplication.java: permite arrancar con
# "python -m app.main" (o con el botón de PyCharm apuntando a este fichero) en
# vez de recordar la línea de uvicorn con sus parámetros.
#
# El loop= es lo importante, y NO es un parche de Windows:
#
# uvicorn 0.36+ elige el bucle de eventos con una factoría, y en Windows la de
# por defecto es ProactorEventLoop. Ese bucle no sabe hacer el paso a TLS a
# mitad de conexión que exige el protocolo MySQL (aiomysql duplica el socket y
# lo reengancha al bucle ya cifrado), y la conexión a Aiven muere con un
#     OperationalError (2003) / OSError [WinError 87] El parámetro no es correcto
# que no dice absolutamente nada del problema real.
#
# "asyncio:SelectorEventLoop" es una ruta de importación que uvicorn acepta en
# --loop. Sirve en las dos plataformas sin comprobar sys.platform, porque
# SelectorEventLoop existe también en Linux: allí ES el bucle por defecto
# (epoll), así que en el VPS esta línea no cambia nada.
#
# Truco para depurar: si vuelves a ver un WinError 87 en un handshake, repite la
# prueba con el selector. El Proactor oculta la causa real (en su día tapó un
# CERTIFICATE_VERIFY_FAILED, que era el problema de verdad).
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",  # en el contenedor será 0.0.0.0, desde el CMD del Dockerfile
        port=settings.port,
        reload=settings.environment == "dev",
        loop="asyncio:SelectorEventLoop",
    )
