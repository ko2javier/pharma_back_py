# tests/integration/test_ventas_postgres.py
#
# Nacio el 2026-11-28, de la revision de fondo del borrado logico. Dos fallos
# que no reventaban:
#
#   * Vender un articulo RETIRADO daba 200: la FK fk_articulos_ventas solo
#     exige que el codigo exista, y el de un retirado existe (sigue ocupado a
#     proposito). Decidido por Jabier: 404, como el resto. Desde el 2026-12-19
#     lo fija test_ticket_postgres.py.
#   * UNA venta con nameproducto NULL (la columna lo admite) tumbaba GET
#     /ventas/all entero con un 500 al serializar -- la pantalla desde la que
#     se cancela, que desde el 28/11 si sabe cancelarla.
from datetime import date, time

from app.models.articulo_model import Articulos
from app.models.user_model import Users
from app.models.venta_model import Ventas

ACTIVO = "8470001111111"


async def _preparar(sesion) -> None:
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    sesion.add(Articulos(nombre="Ibuprofeno 600mg", categoria="A", precio=3.2, cantidad=10, codigo=ACTIVO))
    await sesion.commit()


async def test_una_venta_sin_nombre_no_tumba_la_lista(client, autenticar, sesion):
    await _preparar(sesion)
    sesion.add(Ventas(fecha=date(2026, 11, 28), hora=time(12, 0), username="tester", dnicliente="1",
                      nameproducto=None, cantidad=1, importe=3.2, codigo=ACTIVO))
    sesion.add(Ventas(fecha=date(2026, 11, 28), hora=time(12, 1), username="tester", dnicliente="2",
                      nameproducto="Ibuprofeno 600mg", cantidad=1, importe=3.2, codigo=ACTIVO))
    await sesion.commit()
    autenticar()

    todas = await client.get("/ventas/all")
    suyas = await client.get("/ventas/tester")

    assert todas.status_code == 200
    assert sorted((v["nameproducto"] or "") for v in todas.json()) == ["", "Ibuprofeno 600mg"]
    assert suyas.status_code == 200
    assert len(suyas.json()) == 2
