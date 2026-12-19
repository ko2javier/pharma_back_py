# tests/test_permisos_por_rol.py
#
# La tabla de abajo es el "SecurityConfig" por rol del proyecto: qué rutas
# exigen ADMIN/SUPERADMIN además del token. Desde el 12/12/2026 la API exige
# lo que el frontend ya ocultaba al SELLER (antes bastaba cualquier token válido).
# /users/** queda fuera a propósito (decisión expresa).
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routes.activity_log_controller import router as activity_log_router
from app.api.routes.articulo_controller import router as articulo_router
from app.api.routes.auth_controller import router as auth_router
from app.api.routes.cima_controller import router as cima_router
from app.api.routes.pedido_controller import router as pedido_router
from app.api.routes.user_controller import router as user_router
from app.api.routes.venta_cancelada_controller import router as venta_cancelada_router
from app.api.routes.venta_controller import router as venta_router
from app.services.activity_log_service import ActivityLogService
from app.services.articulo_service import ArticuloService
from app.services.pedido_service import PedidoService
from app.services.venta_cancelada_service import VentaCanceladaService
from app.services.venta_service import VentaService

# (método, ruta) -> roles permitidos. Si una ruta gana o pierde una
# restricción, test_tabla_de_roles_exacta se pone rojo y hay que venir aquí.
SOLO_ADMIN = ("ADMIN", "SUPERADMIN")
RESTRINGIDAS = {
    ("PUT", "/articulos/updateItem"): SOLO_ADMIN,
    ("DELETE", "/articulos/{id}"): SOLO_ADMIN,
    ("DELETE", "/ventas/cancelar/{id}"): SOLO_ADMIN,
    # GET /cancelaciones queda ABIERTO a todos los roles: lo usa Estadísticas.
    ("POST", "/cancelaciones"): SOLO_ADMIN,
    ("POST", "/pedidos/proponer"): SOLO_ADMIN,
    ("POST", "/pedidos/{id}/aprobar"): SOLO_ADMIN,
    ("POST", "/pedidos/{id}/rechazar"): SOLO_ADMIN,
    ("POST", "/pedidos/{id}/recibir"): SOLO_ADMIN,
}

METODOS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _roles_de(ruta):
    """Roles de un require_role puesto en el decorador de la ruta, o None.

    require_role guarda 'roles' en la clausura de role_checker: es la única
    forma de leerlos sin lanzar peticiones.
    """
    for dep in ruta.dependencies:
        call = dep.dependency
        if getattr(call, "__name__", "") == "role_checker":
            cierre = dict(zip(call.__code__.co_freevars, (c.cell_contents for c in call.__closure__)))
            return tuple(cierre["roles"])
    return None


def _todas_las_rutas():
    # Se recorren los routers de cada controlador, no app.routes: en FastAPI
    # 0.141.1 app.routes no aplana los routers incluidos (ver test_router_gate).
    # route.path ya lleva el prefijo del router.
    routers = [articulo_router, user_router, venta_router, venta_cancelada_router,
               activity_log_router, cima_router, auth_router, pedido_router]
    return [r for router in routers for r in router.routes]


def test_hay_rutas_alcanzables():
    # Control del propio recorrido: que no quede vacío y verde sin avisar.
    assert len(_todas_las_rutas()) >= 28


def test_tabla_de_roles_exacta():
    reales = {}
    for ruta in _todas_las_rutas():
        roles = _roles_de(ruta)
        if roles is None:
            continue
        for m in ruta.methods & METODOS:
            reales[(m, ruta.path)] = roles
    assert reales == RESTRINGIDAS


# ---------------------------------------------------------------- HTTP
@pytest.fixture
def servicios(monkeypatch):
    for clase, nombres in (
        (ArticuloService, ("update_item", "get_by_id", "delete_articulo_by_id")),
        (VentaService, ("cancelar_venta",)),
        (VentaCanceladaService, ("obtener_todas", "registrar_cancelacion")),
        (PedidoService, ("proponer", "aprobar", "rechazar", "recibir")),
        (ActivityLogService, ("log",)),
    ):
        for n in nombres:
            monkeypatch.setattr(clase, n, AsyncMock(return_value=MagicMock()))
    # obtener_todas devuelve una lista (response_model=list)
    monkeypatch.setattr(VentaCanceladaService, "obtener_todas", AsyncMock(return_value=[]))


PETICIONES = [
    ("PUT", "/articulos/updateItem"),
    ("DELETE", "/articulos/1"),
    ("DELETE", "/ventas/cancelar/1?responsable=x"),
    ("POST", "/cancelaciones"),
    ("POST", "/pedidos/proponer"),
    ("POST", "/pedidos/1/aprobar"),
    ("POST", "/pedidos/1/rechazar"),
    ("POST", "/pedidos/1/recibir"),
]


@pytest.mark.parametrize("metodo,url", PETICIONES)
async def test_SELLER_recibe_403(client, autenticar, servicios, metodo, url):
    autenticar(permiso="SELLER")
    r = await client.request(metodo, url)
    assert r.status_code == 403
    assert r.json()["detail"] == "No tienes permiso para acceder a este recurso"


@pytest.mark.parametrize("permiso", ["ADMIN", "SUPERADMIN"])
@pytest.mark.parametrize("metodo,url", PETICIONES)
async def test_ADMIN_y_SUPERADMIN_no_reciben_403(client, autenticar, servicios, metodo, url, permiso):
    autenticar(permiso=permiso)
    r = await client.request(metodo, url)
    # Sin body, PUT/POST dan 422: vale, lo que se prueba es que el rol pasa.
    assert r.status_code != 403


async def test_SELLER_puede_listar_cancelaciones(client, autenticar, servicios):
    # Estadísticas (visible para todos los roles) llama a GET /cancelaciones.
    autenticar(permiso="SELLER")
    r = await client.get("/cancelaciones")
    assert r.status_code == 200
