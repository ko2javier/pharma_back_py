# app/proveedor/main.py
#
# NUEVO (2026-12-20). El proveedor SIMULADO: un programa aparte que hace de la
# empresa a la que la farmacia compra. Va en la misma imagen que la API pero
# corre en su propio contenedor, con su propia base (un fichero SQLite): la API
# solo lo conoce por HTTP, como conoceria a uno de verdad.
#
# Lo unico importante que hace: un mismo numero de pedido crea UN pedido, lo
# manden las veces que lo manden.
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

app = FastAPI(title="Proveedor simulado")


class PedidoRecibido(BaseModel):
    numero: str = Field(min_length=1, max_length=40)
    codigo: str = Field(min_length=1, max_length=13)
    cantidad: int = Field(gt=0)


@contextmanager
def _base() -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(os.environ.get("PROVEEDOR_DB", "proveedor.db"), timeout=10)) as con:
        with con:   # commit al salir bien, rollback si algo falla
            con.execute("""CREATE TABLE IF NOT EXISTS pedidos (
                numero TEXT PRIMARY KEY, codigo TEXT NOT NULL, cantidad INTEGER NOT NULL,
                veces INTEGER NOT NULL DEFAULT 1)""")
            yield con


@app.post("/pedidos", status_code=201)
def recibir(pedido: PedidoRecibido, response: Response) -> PedidoRecibido:
    """201 si es nuevo, 200 si ya lo tenia, 409 si el numero es de OTRO pedido."""
    with _base() as con:
        # 'veces' cuenta las llamadas repetidas: asi se puede ver que las hubo y
        # que no crearon nada.
        codigo, cantidad, veces = con.execute(
            """INSERT INTO pedidos (numero, codigo, cantidad) VALUES (?, ?, ?)
               ON CONFLICT (numero) DO UPDATE SET veces = veces + 1
               RETURNING codigo, cantidad, veces""",
            (pedido.numero, pedido.codigo, pedido.cantidad),
        ).fetchone()
    if (codigo, cantidad) != (pedido.codigo, pedido.cantidad):
        raise HTTPException(409, f"El pedido {pedido.numero} ya existe con otros datos")
    if veces > 1:
        response.status_code = 200
    return pedido


@app.get("/pedidos")
def listar() -> list[dict]:
    with _base() as con:
        filas = con.execute("SELECT numero, codigo, cantidad, veces FROM pedidos ORDER BY rowid").fetchall()
    return [dict(zip(("numero", "codigo", "cantidad", "veces"), f)) for f in filas]


@app.get("/")
def salud() -> dict:
    return {"status": "ok"}
