# tests/test_venta_controller.py
#
# NIVEL 2: los 4 endpoints de /ventas.
#
# El valor de este fichero esta en los codigos, que son un muestrario de
# incoherencias del Java que hay que replicar tal cual:
#
#   GET  /ventas/all          lista vacia -> 204   (pero /cancelaciones da 200 [])
#   DELETE /ventas/cancelar/1 exito       -> 200 con cuerpo vacio (no 204)
#
# Y una cosa que no es un codigo:
#   * El 'responsable' de la cancelacion llega por query param y el Java no lo
#     valida: se puede firmar con el nombre de otro. Por eso el CANCEL_SALE
#     guarda el username DEL TOKEN, que es otra cosa distinta a proposito.
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm.exc import StaleDataError

from app.exceptions.custom import InsufficientStockException, ResourceNotFoundException
from app.services.venta_service import VentaService
from tests.conftest import construir_venta


@pytest.fixture
def servicio(monkeypatch):
    espias = {}
    for nombre in ("get_all", "get_all_by_username", "registrar_ticket",
                   "cancelar_venta"):
        espia = AsyncMock()
        monkeypatch.setattr(VentaService, nombre, espia)
        espias[nombre] = espia
    return espias


# -------------------------------------------------------------------------
# GET /ventas/all  y  GET /ventas/{username}
# -------------------------------------------------------------------------
async def test_listar_todas_las_ventas_devuelve_200(client, autenticar, servicio):
    autenticar()
    servicio["get_all"].return_value = [construir_venta()]

    r = await client.get("/ventas/all")

    assert r.status_code == 200
    assert r.json()[0]["dnicliente"] == "12345678A"


async def test_el_json_dice_username_aunque_la_columna_se_llame_id_username(
    client, autenticar, servicio
):
    """La columna de MySQL es id_username; el atributo Python es username, y el
    JSON que siempre vio el frontend es "username" (Jackson serializaba el
    campo Java, no la columna). Si esto cambiara, el historial de ventas del
    Angular se quedaria en blanco."""
    autenticar()
    servicio["get_all"].return_value = [construir_venta(username="ko2")]

    r = await client.get("/ventas/all")

    assert r.json()[0]["username"] == "ko2"
    assert "id_username" not in r.json()[0]


async def test_sin_ventas_da_204_sin_cuerpo(client, autenticar, servicio):
    autenticar()
    servicio["get_all"].return_value = []

    r = await client.get("/ventas/all")

    assert r.status_code == 204
    assert r.content == b""


async def test_ventas_all_no_se_lo_come_la_ruta_username(client, autenticar, servicio):
    """Tercera aparicion de la colision de rutas en el proyecto (antes paso con
    /users/all y con /articulos). Se comprueba viendo a que funcion del
    service llega la peticion, no leyendo el orden en el fichero."""
    autenticar()
    servicio["get_all"].return_value = [construir_venta()]

    await client.get("/ventas/all")

    servicio["get_all"].assert_awaited_once()
    servicio["get_all_by_username"].assert_not_awaited()


async def test_ventas_de_un_usuario_devuelve_200(client, autenticar, servicio):
    autenticar()
    servicio["get_all_by_username"].return_value = [construir_venta(username="ko2")]

    r = await client.get("/ventas/ko2")

    assert r.status_code == 200
    assert servicio["get_all_by_username"].await_args.args[1] == "ko2"


async def test_usuario_sin_ventas_da_204(client, autenticar, servicio):
    autenticar()
    servicio["get_all_by_username"].return_value = []

    r = await client.get("/ventas/fulano")

    assert r.status_code == 204


# -------------------------------------------------------------------------
# DELETE /ventas/cancelar/{id}
# -------------------------------------------------------------------------
async def test_cancelar_devuelve_200_con_cuerpo_vacio(client, autenticar, servicio):
    # 200 y no 204: el Java devuelve ResponseEntity<Void> con ok().
    autenticar()
    servicio["cancelar_venta"].return_value = None

    r = await client.delete("/ventas/cancelar/1?responsable=admin")

    assert r.status_code == 200
    assert r.content == b""


async def test_cancelar_sin_el_parametro_responsable_da_422(client, autenticar, servicio):
    """'responsable' es obligatorio: no tiene valor por defecto en la firma del
    endpoint, asi que FastAPI lo exige como query param."""
    autenticar()

    r = await client.delete("/ventas/cancelar/1")

    assert r.status_code == 422
    servicio["cancelar_venta"].assert_not_awaited()


async def test_cancelar_una_venta_inexistente_da_404_y_no_500(client, autenticar, servicio):
    """Antes el service lanzaba un ValueError con el comentario "mas adelante
    el controlador atrapara esto". No lo atrapaba nadie: 500."""
    autenticar()
    servicio["cancelar_venta"].side_effect = ResourceNotFoundException(
        "Venta no encontrada con id: 999"
    )

    r = await client.delete("/ventas/cancelar/999?responsable=admin")

    assert r.status_code == 404
    assert r.json() == {"error": "Venta no encontrada con id: 999"}


async def test_el_log_guarda_quien_lo_pidio_no_quien_firma(client, autenticar, servicio, log):
    """Son dos cosas distintas a proposito. El 'responsable' lo elige el
    cliente y el Java no lo valida (se puede firmar con el nombre de otro); el
    CANCEL_SALE guarda el username del TOKEN, que no se puede falsificar."""
    autenticar(username="vendedor7")
    servicio["cancelar_venta"].return_value = None

    await client.delete("/ventas/cancelar/42?responsable=el_jefe")

    args = log.await_args.args
    assert args[1] == "vendedor7"      # del token
    assert args[2] == "CANCEL_SALE"
    assert args[3] == "id=42"
    # Y el que firma la cancelacion en la tabla es el otro:
    assert servicio["cancelar_venta"].await_args.args[2] == "el_jefe"


async def test_si_la_cancelacion_falla_no_se_registra_nada(client, autenticar, servicio, log):
    autenticar()
    servicio["cancelar_venta"].side_effect = ResourceNotFoundException("no existe")

    await client.delete("/ventas/cancelar/999?responsable=admin")

    log.assert_not_awaited()


# -------------------------------------------------------------------------
# POST /ventas/ticket (2026-12-19): venta y stock en una sola peticion
# -------------------------------------------------------------------------
async def test_ticket_da_201_y_pasa_usuario_e_ip_al_service(client, autenticar, servicio):
    autenticar(username="vendedor7")
    servicio["registrar_ticket"].return_value = [construir_venta()]

    r = await client.post("/ventas/ticket", json={
        "dnicliente": "99999001S", "lineas": [{"codigo": "8470001234567", "cantidad": 2}]})

    assert r.status_code == 201
    args = servicio["registrar_ticket"].await_args.args
    assert args[1] == "vendedor7"   # del token, no del cuerpo
    assert args[3]                  # client_ip


@pytest.mark.parametrize("cuerpo", [
    {"dnicliente": "99999001S", "lineas": []},
    {"dnicliente": "99999001S", "lineas": [{"codigo": "1", "cantidad": 0}]},
    {"dnicliente": "99999001S", "lineas": [{"codigo": "1", "cantidad": -3}]},
    {"dnicliente": "", "lineas": [{"codigo": "1", "cantidad": 1}]},
    {"dnicliente": "9" * 21, "lineas": [{"codigo": "1", "cantidad": 1}]},
    {"lineas": [{"codigo": "1", "cantidad": 1}]},
], ids=["sin_lineas", "cantidad_cero", "cantidad_negativa", "dni_vacio", "dni_largo", "sin_dni"])
async def test_un_ticket_mal_formado_da_422_y_no_llega_al_service(client, autenticar, servicio, cuerpo):
    autenticar()

    r = await client.post("/ventas/ticket", json=cuerpo)

    assert r.status_code == 422
    servicio["registrar_ticket"].assert_not_awaited()


@pytest.mark.parametrize("error,codigo,texto", [
    (ResourceNotFoundException("Artículo no encontrado: 1"), 404, "Artículo no encontrado: 1"),
    (InsufficientStockException("Stock insuficiente de X"), 409, "Stock insuficiente de X"),
    (StaleDataError("version mismatch"), 409, "otro usuario"),
], ids=["no_existe", "sin_stock", "bloqueo_optimista"])
async def test_los_fallos_del_ticket_salen_con_su_codigo_y_la_clave_error(
    client, autenticar, servicio, error, codigo, texto
):
    """El 409 tiene aviso propio en el carrito del Angular (STOCK_CAMBIADO)."""
    autenticar()
    servicio["registrar_ticket"].side_effect = error

    r = await client.post("/ventas/ticket", json={
        "dnicliente": "99999001S", "lineas": [{"codigo": "1", "cantidad": 1}]})

    assert r.status_code == codigo
    assert texto in r.json()["error"]
