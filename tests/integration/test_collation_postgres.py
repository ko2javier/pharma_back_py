# tests/integration/test_collation_postgres.py
#
# Nacio el 2026-11-28, con el paso de MySQL (Aiven) a Postgres. Es el punto
# "collation desde find_by_nombre_containing" que ESTRUCTURA §9 ter tenia
# pendiente, y con el cambio de motor deja de ser un detalle: es lo primero
# que se rompe.
#
# En MySQL, la collation utf8mb4_general_ci de las columnas hacia que el
# texto se comparara sin mayusculas ni tildes, en el =, en el LIKE y en el
# UNIQUE, sin que el codigo dijera nada. Postgres distingue las dos cosas por
# defecto. tests/schema.sql lo recupera con la collation ci_ai en cada
# columna de texto; si alguien la quita, o cambia de motor otra vez, ningun
# otro test se entera: con la sesion falsa no hay collation, y los demas de
# esta carpeta usan siempre las mismas mayusculas al escribir y al buscar.
#
# Que fija cada uno, y por que importa fuera de los tests:
#   * buscar         -> GET /articulos/search y el 409 de alta de CIMA
#   * find_by_username -> el login y cada peticion autenticada (deps.py)
#   * UNIQUE         -> que no puedan existir 'tester' y 'Tester' a la vez
import pytest
from sqlalchemy.exc import IntegrityError

from app.models.articulo_model import Articulos
from app.models.user_model import Users
from app.repositories.articulo_repository import ArticuloRepository
from app.repositories.user_repository import UserRepository


async def _articulo(sesion, nombre: str, codigo: str) -> None:
    sesion.add(Articulos(nombre=nombre, categoria="Analgesico", precio=4.50,
                         cantidad=10, codigo=codigo))
    await sesion.commit()


@pytest.mark.parametrize("busqueda", ["ibuprofeno", "IBUPROFENO", "uProf"])
async def test_buscar_articulo_no_distingue_mayusculas(sesion, busqueda):
    await _articulo(sesion, "Ibuprofeno 600mg", "8470001111111")

    encontrados = await ArticuloRepository.find_by_nombre_containing(sesion, busqueda)

    assert [a.nombre for a in encontrados] == ["Ibuprofeno 600mg"]


async def test_buscar_articulo_no_distingue_tildes(sesion):
    """'cafe' encuentra 'Cafeína': el ai de utf8mb4_0900_ai_ci, y lo que
    hacia general_ci con las vocales acentuadas."""
    await _articulo(sesion, "Cafeína 200mg", "8470002222222")

    encontrados = await ArticuloRepository.find_by_nombre_containing(sesion, "cafeina")

    assert [a.nombre for a in encontrados] == ["Cafeína 200mg"]


async def test_buscar_articulo_no_devuelve_lo_que_no_contiene(sesion):
    """Control: sin el, una collation que lo dejara pasar TODO tambien
    pondria en verde los dos de arriba."""
    await _articulo(sesion, "Ibuprofeno 600mg", "8470001111111")

    assert await ArticuloRepository.find_by_nombre_containing(sesion, "paracetamol") == []


async def test_find_by_username_no_distingue_mayusculas(sesion):
    """El login de 'Tester' encuentra al usuario 'tester', como en MySQL."""
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    await sesion.commit()

    usuario = await UserRepository.find_by_username(sesion, "Tester")

    assert usuario is not None
    assert usuario.username == "tester"


async def test_username_unico_sin_distinguir_mayusculas(sesion):
    sesion.add(Users(username="tester", password="x", enabled=True, permiso="ADMIN"))
    await sesion.commit()

    sesion.add(Users(username="TESTER", password="y", enabled=True, permiso="SELLER"))
    with pytest.raises(IntegrityError) as error:
        await sesion.commit()

    # 23505 = unique_violation, y en la restriccion 'username' del esquema.
    assert error.value.orig.sqlstate == "23505"
    assert "username" in str(error.value.orig)
