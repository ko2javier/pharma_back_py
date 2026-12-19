# app/api/routes/router.py
#
# Este fichero es el equivalente de SecurityConfig.java: la tabla de qué exige
# cada prefijo, leída de arriba abajo. Consolidado aquí el 2026-10-04; antes
# cada controlador llevaba su propio dependencies=[...], y con las reglas
# repartidas por los ficheros no se veía de un vistazo qué estaba abierto — que
# es justo el agujero que apareció dos pasos seguidos (artículos en el 9 y
# users en el 9 bis).
#
# Equivalencia con el SecurityConfig del backend Java:
#
#   .requestMatchers("/auth/**").permitAll()           -> include_router(auth_router)  [sin dependencies]
#   .requestMatchers("/activity-log/**").hasRole(...)   -> (Java: sólo SUPERADMIN; el Python usa get_current_user + enmascarado de IP desde el 12/12/2026)
#   .anyRequest().authenticated()                       -> dependencies=[Depends(get_current_user)]
#
# Reglas por ruta, desde el 12/12/2026 (van en el decorador de cada ruta, con
# dependencies=[Depends(require_role("ADMIN", "SUPERADMIN"))]; el Java no las
# tenía, el front ya las ocultaba al SELLER y ahora la API las exige):
#
#   .requestMatchers(PUT,    "/articulos/updateItem").hasAnyRole("ADMIN", "SUPERADMIN")
#   .requestMatchers(DELETE, "/articulos/{id}").hasAnyRole("ADMIN", "SUPERADMIN")
#   .requestMatchers(DELETE, "/ventas/cancelar/{id}").hasAnyRole("ADMIN", "SUPERADMIN")
#   .requestMatchers(POST,   "/cancelaciones").hasAnyRole("ADMIN", "SUPERADMIN")
#   GET /cancelaciones: abierto a todos los roles (lo usa Estadísticas, visible para todos).
#   /activity-log/all: cualquier rol; a los que no son SUPERADMIN se les
#   enmascara la IP en la respuesta (ver activity_log_controller.py).
#   /users/**: SIN cambios (fuera de alcance por decisión expresa).
#
# La lista exacta está fijada en tests/test_permisos_por_rol.py.
#
# OJO, la diferencia que de verdad importa: en Spring, .anyRequest() es un
# CAJÓN DE SASTRE que cubre todo lo que no hayas listado antes, así que un
# @RestController nuevo nace protegido aunque te olvides de él. Aquí NO hay
# cajón de sastre: un include_router() sin dependencies nace ABIERTO. Por eso
# esta lista es la checklist obligatoria al cerrar cada paso.
from fastapi import APIRouter, Depends

# TU VERSIÓN: from app.api.routes import user_controller
# Importaba el MÓDULO, no el APIRouter que hay dentro. include_router() espera
# un APIRouter y un módulo no lo es: revienta al arrancar (ver abajo).
from app.api.routes.auth_controller import router as auth_router
from app.api.routes.articulo_controller import router as articulo_router
from app.api.routes.user_controller import router as user_router
from app.api.routes.venta_controller import router as venta_router
from app.api.routes.venta_cancelada_controller import router as venta_cancelada_router
from app.api.routes.activity_log_controller import router as activity_log_router
from app.api.routes.cima_controller import router as cima_router
from app.api.routes.pedido_controller import router as pedido_router
from app.api.deps import get_current_user, require_role

api_router = APIRouter()

# /auth/** -> PÚBLICO (permitAll).
# Si /auth/login exigiera token no habría forma de conseguir el primer token:
# el huevo y la gallina. /auth/protected sí valida el JWT, pero lo pide como
# parámetro dentro del propio controlador, no como gate del prefijo.
api_router.include_router(auth_router)

# /articulos/** -> AUTENTICADO.
# Sin esta línea los siete endpoints no existen, aunque el fichero esté
# escrito: es el equivalente a que Spring no escanee el @RestController. Un
# 404 de FastAPI y ninguna pista de por qué.
api_router.include_router(
    articulo_router,
    dependencies=[Depends(get_current_user)],
)

# /users/** -> AUTENTICADO.
# Las reglas finas (un ADMIN no modifica ni borra a otro ADMIN/SUPERADMIN; un
# SELLER no escribe) NO pueden estar aquí: dependen del rol del usuario
# OBJETIVO, no del que llama, así que viven en user_controller y registran un
# FORBIDDEN_ACTION en el activity_log antes de devolver el 403.
# TU VERSIÓN: api_router.include_router(user_controller)  <- el módulo
api_router.include_router(
    user_router,
    dependencies=[Depends(get_current_user)],
)

# /ventas/** -> AUTENTICADO.
# Los cinco endpoints, incluido el DELETE /cancelar/{id}. En el Java tampoco hay
# control de rol aquí: cualquiera con token válido puede cancelar una venta
# ajena, y el 'responsable' que queda firmando en el historial lo elige el
# cliente. No se endurece (al contrario que /users): el frontend usa esta
# pantalla con los tres roles, así que pedir ADMIN rompería al vendedor.
api_router.include_router(
    venta_router,
    dependencies=[Depends(get_current_user)],
)

# /cancelaciones -> AUTENTICADO (GET abierto a todos los roles, ver su controlador; POST sólo ADMIN/SUPERADMIN).
# Prefijo aparte porque en el Java son dos @RestController distintos, aunque
# escriban la misma tabla que /ventas/cancelar.
api_router.include_router(
    venta_cancelada_router,
    dependencies=[Depends(get_current_user)],
)

# /pedidos -> AUTENTICADO; proponer y decidir exigen ADMIN en su controlador.
api_router.include_router(
    pedido_router,
    dependencies=[Depends(get_current_user)],
)

# /activity-log/** -> Java: sólo SUPERADMIN (hasRole("SUPERADMIN"), SecurityConfig:64).
# Python desde el 12/12/2026: cualquier rol autenticado, con la IP enmascarada.
# El único endpoint que no es "autenticado" a secas, y el primer
# uso real de require_role en el proyecto.
#
# Dos detalles de la equivalencia que no son evidentes:
#
#   1. En Spring, hasRole("SUPERADMIN") compara contra la authority
#      ROLE_SUPERADMIN: el prefijo lo pone Spring por su cuenta. Aquí NO hay
#      prefijo que poner, porque require_role compara contra Users.permiso tal
#      cual está en la BD ("SUPERADMIN"). Si se escribiera "ROLE_SUPERADMIN"
#      no entraría nadie, y sin ruido: un 403 permanente.
#   2. require_role ya depende de get_current_user por dentro, así que esta
#      línea cubre también la autenticación. No hace falta añadir los dos: con
#      los dos, el 401 por falta de token sale igual, pero se declara dos veces
#      la misma dependencia.
# ANTES (hasta el 12/12/2026): dependencies=[Depends(require_role("SUPERADMIN"))]
# Decidido el 12/12/2026 por Jabier: la app es un escaparate público, todos los
# roles pueden leer el historial; los que no son SUPERADMIN ven las IPs
# enmascaradas (lo hace el controlador).
api_router.include_router(
    activity_log_router,
    dependencies=[Depends(get_current_user)],
)

# /api/cima/** -> AUTENTICADO (paso 12).
# Los tres endpoints de AEMPS + IA. En el Java es .anyRequest().authenticated():
# ningún rol concreto, los tres roles validan medicamentos desde el almacén.
# Sin esta línea serían un proxy ABIERTO a AEMPS y, peor, a la IA (que cuesta
# dinero por llamada).
api_router.include_router(
    cima_router,
    dependencies=[Depends(get_current_user)],
)
