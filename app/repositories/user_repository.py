# app/repositories/user_repository.py
from collections.abc import Sequence
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_model import Users


class UserRepository:

    # LO VIEJO:
    #     async def find_by_username(session: AsyncSession, username: str) -> Optional[Users]:
    @staticmethod
    async def find_by_username(session: AsyncSession, username: str) -> Users | None:
        """Equivalente a Optional<Users> findByUsername(String username)"""
        stmt = select(Users).where(Users.username == username)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def find_by_id(session: AsyncSession, user_id: int) -> Users | None:
        """Equivalente al findById de JpaRepository, pero SOLO usuarios activos."""
        # LO VIEJO (hasta el 2026-11-28): return await session.get(Users, user_id)
        #
        # Con el borrado logico (enabled=False), eso devolvia tambien a los
        # borrados: borrar dos veces daba 204 y 204 con dos DELETE_USER en el
        # log, y actualizar a un borrado funcionaba. Lo encontro el revisor; es
        # el mismo fallo que articulo_repository.find_by_id ya habia corregido.
        # Decidido por Jabier el 28/11: un usuario borrado DESAPARECE, como en
        # el Java (que borraba la fila). session.get no admite WHERE, y si el
        # objeto ya esta en la sesion ni consulta la base: un select.
        stmt = select(Users).where(Users.id == user_id, Users.enabled == True)  # noqa: E712
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    async def find_all(session: AsyncSession) -> Sequence[Users]:
        """Equivalente al findAll de JpaRepository, SOLO usuarios activos."""
        # LO VIEJO: stmt = select(Users)
        # GET /users/all listaba a los borrados, y la pantalla de usuarios los
        # pintaba igual que a los activos (no tiene columna enabled).
        stmt = select(Users).where(Users.enabled == True)  # noqa: E712
        result = await session.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def save(session: AsyncSession, user: Users) -> Users:
        """Equivalente al save de JpaRepository (para inserts)"""
        session.add(user)
        # El commit se suele hacer en el Service, pero si replicamos el comportamiento
        # exacto de JpaRepository.save(), lo incluimos aquí.
        await session.flush()
        # Quitado el 2026-10-05: await session.refresh(user) — un SELECT de más.
        # El motivo, explicado largo, en venta_repository.save.
        return user

    @staticmethod
    async def delete(session: AsyncSession, user: Users) -> None:
        """Equivalente al delete de JpaRepository"""
        await session.delete(user)
        await session.flush()