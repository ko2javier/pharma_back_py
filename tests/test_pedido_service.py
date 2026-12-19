# tests/test_pedido_service.py — la formula del Reponedor, con cuentas hechas a mano
import pytest

from app.services.pedido_service import cantidad_a_pedir


@pytest.mark.parametrize("stock,vendidas,perdidas,esperado", [
    (8, 28, 0, None),      # 1 al dia y queda para 8 dias: aun no
    (7, 28, 0, 14),        # queda para 7 justos: se pide hasta 21
    (30, 280, 0, 180),     # 10 al dia: 30 son tres dias
    (0, 28, 0, 21),
    (0, 0, 28, 21),        # agotado, todo perdidas: se pide igual
    (0, 14, 14, 21),       # la mitad de cada
    (0, 0, 0, 10),         # no se ha vendido, pero no puede faltar: hasta 10
    (1, 2, 0, 9),          # el Omeprazol del 20/12: tenia para 14 dias y no salia
    (5, 0, 0, 5),          # el minimo, justo
    (6, 0, 0, None),       # por encima del minimo y sin ventas
], ids=["sobra", "justo_una_semana", "se_vende_mucho", "agotado", "solo_perdidas", "mitad", "agotado_sin_ventas", "omeprazol", "minimo_justo", "sobre_el_minimo"])
def test_cantidad_a_pedir(stock, vendidas, perdidas, esperado):
    assert cantidad_a_pedir(stock, vendidas, perdidas) == esperado
