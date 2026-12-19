# app/api/routes/pedido_controller.py
#
# NUEVO (2026-12-19), no esta en el Java. Verlos, todos los roles; proponer y
# decidir, solo ADMIN y SUPERADMIN.
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_role
from app.core.database import get_db
from app.models.user_model import Users
from app.schemas.pedido_schema import PedidoOut
from app.services.activity_log_service import ActivityLogService
from app.services.pedido_service import PedidoService

# Sin dependencies=[...]: el gate vive en router.py.
router = APIRouter(prefix="/pedidos", tags=["Pedidos"])

SOLO_ADMIN = [Depends(require_role("ADMIN", "SUPERADMIN"))]


@router.get("", response_model=list[PedidoOut])
async def listar_pedidos(session: AsyncSession = Depends(get_db)):
    """Todos, el mas nuevo primero."""
    return await PedidoService.get_all(session)


@router.post("/proponer", response_model=list[PedidoOut], dependencies=SOLO_ADMIN)
async def proponer_pedidos(session: AsyncSession = Depends(get_db)):
    """Calcula que falta y crea los pedidos. Devuelve solo los nuevos."""
    return await PedidoService.proponer(session)


@router.post("/{id}/aprobar", response_model=PedidoOut, dependencies=SOLO_ADMIN)
async def aprobar_pedido(
        id: int, request: Request,
        session: AsyncSession = Depends(get_db),
        current_user: Users = Depends(get_current_user),
):
    """404 si no existe; 409 si ya lo ha decidido alguien."""
    pedido = await PedidoService.aprobar(session, id, current_user.username)
    await _apuntar(session, current_user, "APPROVE_ORDER", id, request)
    return pedido


@router.post("/{id}/rechazar", response_model=PedidoOut, dependencies=SOLO_ADMIN)
async def rechazar_pedido(
        id: int, request: Request,
        session: AsyncSession = Depends(get_db),
        current_user: Users = Depends(get_current_user),
):
    """404 si no existe; 409 si ya lo ha decidido alguien."""
    pedido = await PedidoService.rechazar(session, id, current_user.username)
    await _apuntar(session, current_user, "REJECT_ORDER", id, request)
    return pedido


@router.post("/{id}/recibir", response_model=PedidoOut, dependencies=SOLO_ADMIN)
async def recibir_pedido(
        id: int, request: Request,
        session: AsyncSession = Depends(get_db),
        current_user: Users = Depends(get_current_user),
):
    """Ha llegado la mercancia. 404 si no existe; 409 si no estaba enviado."""
    pedido = await PedidoService.recibir(session, id, current_user.username, _ip(request))
    await _apuntar(session, current_user, "RECEIVE_ORDER", id, request)
    return pedido


async def _apuntar(session: AsyncSession, usuario: Users, accion: str, id: int, request: Request) -> None:
    await ActivityLogService.log(session, usuario.username, accion, f"id={id}", _ip(request))


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
