# tests/test_pedido_service.py — la formula del Reponedor, con cuentas hechas a mano
import pytest

from app.services.pedido_service import cantidad_a_pedir


@pytest.mark.parametrize("stock,vendidas,perdidas,esperado", [
    (8, 28, 0, None),      # 1 al dia y queda para 8 dias: aun no
    (7, 28, 0, 14),        # queda para 7 justos: se pide hasta 21
    (0, 28, 0, 21),
    (0, 0, 28, 21),        # agotado, todo perdidas: se pide igual
    (0, 14, 14, 21),       # la mitad de cada
    (0, 1, 0, 1),          # se vende uno al mes: se pide uno
    (1, 1, 0, None),       # y con uno en la balda, nada
    (0, 0, 0, None),       # no lo quiere nadie
], ids=["sobra", "justo_una_semana", "agotado", "solo_perdidas", "mitad", "lento", "lento_con_uno", "nadie"])
def test_cantidad_a_pedir(stock, vendidas, perdidas, esperado):
    assert cantidad_a_pedir(stock, vendidas, perdidas) == esperado
