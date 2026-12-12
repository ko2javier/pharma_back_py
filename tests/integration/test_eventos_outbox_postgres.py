# tests/integration/test_eventos_outbox_postgres.py
#
# NUEVO (2026-12-12). Lo que solo una base de verdad puede decir: que el
# evento y el cambio de negocio se guardan en el MISMO commit, y que un fallo
# no deja eventos huerfanos.
from datetime import date, time

from sqlalchemy import func, select

from app.models.articulo_model import Articulos
from app.models.outbox_model import Outbox
from app.models.user_model import Users
from app.models.venta_model import Ventas

CODIGO = "8470001111111"


async def _preparar(sesion, cantidad: int = 10) -> None:
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    sesion.add(Articulos(nombre="Ibuprofeno 600mg", categoria="A", precio=3.2, cantidad=cantidad, codigo=CODIGO))
    await sesion.commit()


async def _outbox(sesion):
    return (await sesion.execute(select(Outbox).order_by(Outbox.id))).scalars().all()


async def _cantidad(sesion) -> int:
    sesion.expire_all()
    return (await sesion.execute(select(Articulos.cantidad).where(Articulos.codigo == CODIGO))).scalar_one()


async def test_cancelar_guarda_sale_cancelled_y_stock_changed_en_el_mismo_commit(client, autenticar, sesion):
    await _preparar(sesion, cantidad=10)
    venta = Ventas(fecha=date(2026, 12, 12), hora=time(12, 0), username="tester", dnicliente="1",
                   nameproducto="Ibuprofeno 600mg", cantidad=3, importe=9.6, codigo=CODIGO)
    sesion.add(venta)
    await sesion.commit()
    id_venta = venta.id
    autenticar()

    r = await client.delete(f"/ventas/cancelar/{id_venta}?responsable=el_jefe")

    assert r.status_code == 200
    assert await _cantidad(sesion) == 13
    filas = await _outbox(sesion)
    por_tipo = {f.event_type: f for f in filas}
    assert sorted(por_tipo) == ["sale.cancelled", "stock.changed"]
    assert por_tipo["sale.cancelled"].sobre["data"]["venta_id"] == id_venta
    assert por_tipo["sale.cancelled"].sobre["data"]["responsable"] == "el_jefe"
    assert por_tipo["stock.changed"].sobre["data"] == {
        "codigo": CODIGO, "cantidad_anterior": 10, "cantidad_nueva": 13, "motivo": "cancelacion",
    }
    assert {f.clave for f in filas} == {CODIGO}
    assert all(f.sobre["username"] == "tester" for f in filas)


async def test_cancelar_una_venta_que_no_existe_no_deja_eventos(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar()

    r = await client.delete("/ventas/cancelar/999?responsable=x")

    assert r.status_code == 404
    assert await _outbox(sesion) == []


async def test_update_stock_con_stock_insuficiente_no_deja_ni_una_fila_en_la_outbox(client, autenticar, sesion):
    """El primer articulo del lote SI se puede descontar; el segundo no. Si los
    eventos se guardaran por separado, quedaria uno huerfano en la outbox."""
    await _preparar(sesion, cantidad=10)
    autenticar()

    r = await client.put("/articulos/updateStock", json=[
        {"codigo": CODIGO, "cantidadVendida": 4},
        {"codigo": CODIGO, "cantidadVendida": 50},
    ])

    assert r.status_code == 409
    assert await _cantidad(sesion) == 10
    assert await _outbox(sesion) == []


async def test_update_stock_correcto_guarda_un_stock_changed_por_articulo(client, autenticar, sesion):
    await _preparar(sesion, cantidad=10)
    autenticar()

    r = await client.put("/articulos/updateStock", json=[{"codigo": CODIGO, "cantidadVendida": 4}])

    assert r.status_code == 200
    (fila,) = await _outbox(sesion)
    assert fila.event_type == "stock.changed"
    assert fila.sobre["data"] == {"codigo": CODIGO, "cantidad_anterior": 10, "cantidad_nueva": 6, "motivo": "venta"}


async def test_update_item_con_cantidad_y_precio_nuevos_guarda_los_dos_eventos(client, autenticar, sesion):
    await _preparar(sesion, cantidad=10)
    autenticar()

    r = await client.put("/articulos/updateItem", json={"codigo": CODIGO, "cantidad": 25, "precio": 5.0})

    assert r.status_code == 200
    por_tipo = {f.event_type: f for f in await _outbox(sesion)}
    assert sorted(por_tipo) == ["article.updated", "stock.changed"]
    assert por_tipo["stock.changed"].sobre["data"]["motivo"] == "ajuste"
    assert por_tipo["stock.changed"].sobre["data"]["cantidad_nueva"] == 25
    assert por_tipo["article.updated"].sobre["data"]["precio"] == 5.0


async def test_update_item_sin_cambios_no_guarda_ningun_evento(client, autenticar, sesion):
    await _preparar(sesion, cantidad=10)
    autenticar()

    r = await client.put("/articulos/updateItem", json={"codigo": CODIGO, "cantidad": 10, "precio": 3.2})

    assert r.status_code == 200
    assert await _outbox(sesion) == []


async def test_insertar_retirar_y_vincular_dejan_su_evento(client, autenticar, sesion):
    await _preparar(sesion)
    autenticar()

    creado = await client.post("/articulos/insert", json={
        "nombre": "Nolotil", "categoria": "A", "precio": 4.5, "cantidad": 20})
    nuevo = creado.json()
    vinculado = await client.patch(f"/articulos/{nuevo['id']}/aemps", json={"aempsCode": "67031", "laboratorio": "Kern"})
    retirado = await client.delete(f"/articulos/{nuevo['id']}")

    assert (creado.status_code, vinculado.status_code, retirado.status_code) == (200, 200, 204)
    filas = await _outbox(sesion)
    assert [f.event_type for f in filas] == ["article.created", "article.aemps_linked", "article.retired"]
    assert {f.clave for f in filas} == {nuevo["codigo"]}
    assert filas[0].sobre["data"]["id"] == nuevo["id"]
    assert filas[0].sobre["data"]["cantidad"] == 20
