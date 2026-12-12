# tests/test_activity_log_controller.py
#
# NIVEL 2: el unico endpoint de /activity-log, y el unico de los 25 que no es
# "autenticado a secas" — pide SUPERADMIN (SecurityConfig.java:64).
#
# Es el primer y unico uso de require_role en el proyecto, asi que estos tests
# prueban tambien la propia fabrica de dependencias de deps.py. Dos detalles
# que no son evidentes y que aqui quedan fijados:
#
#   1. El rol se compara SIN el prefijo ROLE_. Spring lo antepone solo en
#      hasRole(); aqui se compara contra Users.permiso crudo. Con
#      "ROLE_SUPERADMIN" no entraria nadie, y sin hacer ruido.
#   2. require_role ya depende de get_current_user por dentro, asi que el
#      override de la fixture 'autenticar' lo cubre tambien.
from unittest.mock import AsyncMock

import pytest

from app.api.routes.activity_log_controller import enmascarar_ip
from app.services.activity_log_service import ActivityLogService
from tests.conftest import construir_log


@pytest.fixture
def listado(monkeypatch):
    # OJO: aqui se parchea get_all, no log. La fixture 'log' del conftest ya
    # sustituye la escritura en todos los tests; esta es la lectura.
    espia = AsyncMock()
    monkeypatch.setattr(ActivityLogService, "get_all", espia)
    return espia


async def test_sin_token_da_401(client, listado):
    r = await client.get("/activity-log/all")
    assert r.status_code == 401
    listado.assert_not_awaited()


# ANTES (hasta el 12/12/2026): ADMIN y SELLER recibían 403.
# Decidido el 12/12/2026 por Jabier: la app es un escaparate público, todos los
# roles leen el historial; los que no son SUPERADMIN ven las IPs enmascaradas.
# @pytest.mark.parametrize("permiso", ["ADMIN", "SELLER"])
# async def test_un_rol_que_no_es_SUPERADMIN_recibe_403(client, autenticar, listado, permiso):
#     autenticar(permiso=permiso)
#     r = await client.get("/activity-log/all")
#     assert r.status_code == 403
#     assert r.json()["detail"] == "No tienes permiso para acceder a este recurso"
#     listado.assert_not_awaited()
@pytest.mark.parametrize("permiso", ["ADMIN", "SELLER"])
async def test_un_rol_que_no_es_SUPERADMIN_recibe_200_con_la_IP_enmascarada(
    client, autenticar, listado, permiso
):
    autenticar(permiso=permiso)
    listado.return_value = [construir_log(ip_address="83.45.12.7")]

    r = await client.get("/activity-log/all")

    assert r.status_code == 200
    assert r.json()[0]["ipAddress"] == "83.45.x.x"


async def test_enmascarar_no_toca_el_objeto_ORM(client, autenticar, listado):
    """Se enmascara la copia de la respuesta; el objeto de la sesión queda igual."""
    autenticar(permiso="SELLER")
    registro = construir_log(ip_address="83.45.12.7")
    listado.return_value = [registro]

    await client.get("/activity-log/all")

    assert registro.ip_address == "83.45.12.7"


async def test_SUPERADMIN_ve_la_IP_completa(client, autenticar, listado):
    autenticar(permiso="SUPERADMIN")
    listado.return_value = [construir_log(ip_address="83.45.12.7")]

    r = await client.get("/activity-log/all")

    assert r.json()[0]["ipAddress"] == "83.45.12.7"


async def test_un_SUPERADMIN_entra(client, autenticar, listado):
    autenticar(permiso="SUPERADMIN")
    listado.return_value = [construir_log()]

    r = await client.get("/activity-log/all")

    assert r.status_code == 200
    assert len(r.json()) == 1


# ANTES (hasta el 12/12/2026): "ROLE_SUPERADMIN" daba 403.
# Ahora entra (200) pero NO es SUPERADMIN, así que ve la IP enmascarada.
async def test_el_rol_se_compara_sin_el_prefijo_ROLE_(client, autenticar, listado):
    """Un permiso que YA trajera el prefijo no cuenta como SUPERADMIN: ve la IP enmascarada."""
    autenticar(permiso="ROLE_SUPERADMIN")
    listado.return_value = [construir_log(ip_address="83.45.12.7")]

    r = await client.get("/activity-log/all")

    assert r.status_code == 200
    assert r.json()[0]["ipAddress"] == "83.45.x.x"


@pytest.mark.parametrize("ip,esperada", [
    ("83.45.12.7", "83.45.x.x"),
    ("2a01:4f8:1c1a:abcd::1", "2a01:4f8:x:x"),
    ("::1", "0:0:x:x"),
    (None, None),
    ("unknown", "unknown"),
    ("testclient", "testclient"),
])
def test_enmascarar_ip(ip, esperada):
    assert enmascarar_ip(ip) == esperada


async def test_lista_vacia_da_200_y_no_204(client, autenticar, listado):
    """El 204 de /articulos NO se copia aqui: ArticuloController.java:44-50
    hace noContent(), ActivityLogController.java:19 devuelve la List pelada.
    Comprobado en el Java antes de escribirlo."""
    autenticar(permiso="SUPERADMIN")
    listado.return_value = []

    r = await client.get("/activity-log/all")

    assert r.status_code == 200
    assert r.json() == []


async def test_la_ip_sale_como_ipAddress_en_camelCase(client, autenticar, listado):
    autenticar(permiso="SUPERADMIN")
    listado.return_value = [construir_log(ip_address="83.45.12.7")]

    r = await client.get("/activity-log/all")

    assert r.json()[0]["ipAddress"] == "83.45.12.7"
    assert "ip_address" not in r.json()[0]


async def test_devuelve_los_campos_del_contrato(client, autenticar, listado):
    autenticar(permiso="SUPERADMIN")
    listado.return_value = [construir_log()]

    r = await client.get("/activity-log/all")

    assert set(r.json()[0]) == {
        "id", "username", "action", "detail", "ipAddress", "fecha", "hora",
    }


async def test_el_orden_lo_decide_el_service_y_el_endpoint_no_lo_toca(
    client, autenticar, listado
):
    """El ORDER BY fecha DESC, hora DESC vive en el repositorio. El
    controlador no reordena: si lo hiciera, habria dos criterios y ganaria el
    ultimo. Se comprueba que la lista sale en el mismo orden que la devolvio
    el service."""
    autenticar(permiso="SUPERADMIN")
    listado.return_value = [
        construir_log(id=3, action="LOGIN_SUCCESS"),
        construir_log(id=2, action="INSERT_USER"),
        construir_log(id=1, action="LOGIN_FAILED"),
    ]

    r = await client.get("/activity-log/all")

    assert [fila["id"] for fila in r.json()] == [3, 2, 1]
