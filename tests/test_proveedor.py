# tests/test_proveedor.py — el proveedor simulado: un numero, un pedido
import httpx
import pytest

from app.proveedor.main import app

PEDIDO = {"numero": "PED-1", "codigo": "8470001111111", "cantidad": 19}


@pytest.fixture
async def proveedor(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVEEDOR_DB", str(tmp_path / "proveedor.db"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://proveedor") as c:
        yield c


async def test_el_mismo_pedido_dos_veces_es_un_solo_pedido(proveedor):
    assert (await proveedor.post("/pedidos", json=PEDIDO)).status_code == 201
    assert (await proveedor.post("/pedidos", json=PEDIDO)).status_code == 200
    assert (await proveedor.get("/pedidos")).json() == [{**PEDIDO, "veces": 2}]


async def test_el_mismo_numero_con_otros_datos_es_un_409_y_no_cambia_nada(proveedor):
    await proveedor.post("/pedidos", json=PEDIDO)
    assert (await proveedor.post("/pedidos", json={**PEDIDO, "cantidad": 500})).status_code == 409
    assert (await proveedor.get("/pedidos")).json()[0]["cantidad"] == 19
