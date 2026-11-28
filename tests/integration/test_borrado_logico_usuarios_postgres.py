# tests/integration/test_borrado_logico_usuarios_postgres.py
#
# Nacio el 2026-11-28, de la revision de fondo del borrado logico. El de
# articulos ya tenia sus invariantes fijadas (test_articulo_cascada_postgres);
# el de usuarios no, y no las cumplia: un usuario borrado (enabled=False)
# seguia en GET /users/all, se podia borrar otra vez (204, con un segundo
# DELETE_USER en el log) y su token seguia valiendo hasta caducar.
#
# Decidido por Jabier el 28/11: un usuario borrado DESAPARECE, como con el
# Java (que borraba la fila). Su nombre sigue ocupado, igual que el codigo de
# un articulo retirado.
#
# Contra la base de verdad porque el filtro es un WHERE: con la sesion falsa
# no hay WHERE que probar.
from sqlalchemy import select, update

from app.core.security import create_access_token
from app.models.user_model import Users


async def _usuarios(sesion) -> int:
    """Crea el que borra (SUPERADMIN) y la victima (SELLER). Devuelve el id de
    la victima."""
    sesion.add(Users(username="jefe", password="x", enabled=True, permiso="SUPERADMIN"))
    victima = Users(username="victima", password="x", enabled=True, permiso="SELLER")
    sesion.add(victima)
    await sesion.commit()
    return victima.id


async def test_un_usuario_borrado_no_sale_en_la_lista(client, autenticar, sesion):
    id_victima = await _usuarios(sesion)
    autenticar(permiso="SUPERADMIN", username="jefe")

    assert (await client.delete(f"/users/{id_victima}")).status_code == 204
    r = await client.get("/users/all")

    assert r.status_code == 200
    assert [u["username"] for u in r.json()] == ["jefe"]


async def test_un_usuario_borrado_da_404_por_nombre(client, autenticar, sesion):
    id_victima = await _usuarios(sesion)
    autenticar(permiso="SUPERADMIN", username="jefe")
    await client.delete(f"/users/{id_victima}")

    assert (await client.get("/users/victima")).status_code == 404


async def test_borrar_dos_veces_da_404_y_no_duplica_el_log(client, autenticar, sesion, log):
    id_victima = await _usuarios(sesion)
    autenticar(permiso="SUPERADMIN", username="jefe")

    primera = await client.delete(f"/users/{id_victima}")
    segunda = await client.delete(f"/users/{id_victima}")

    assert primera.status_code == 204
    assert segunda.status_code == 404
    acciones = [c.args[2] for c in log.await_args_list]
    assert acciones.count("DELETE_USER") == 1


async def test_el_borrado_es_logico(client, autenticar, sesion):
    """La fila sigue (sus ventas y su rastro no se pierden), y por eso su
    nombre sigue ocupado: find_by_username NO filtra."""
    id_victima = await _usuarios(sesion)
    autenticar(permiso="SUPERADMIN", username="jefe")
    await client.delete(f"/users/{id_victima}")

    enabled = (await sesion.execute(select(Users.enabled).where(Users.id == id_victima))).scalar_one()
    assert enabled is False


async def test_el_token_de_un_usuario_borrado_deja_de_valer(client, sesion):
    """Token REAL, sin autenticar(): lo que se prueba es get_current_user.
    El del usuario activo es el control: sin el, un 401 podria venir de un
    token mal hecho y el test pasaria igual."""
    await _usuarios(sesion)
    await sesion.execute(update(Users).where(Users.username == "victima").values(enabled=False))
    await sesion.commit()

    def cabecera(usuario: str, permiso: str) -> dict:
        return {"Authorization": f"Bearer {create_access_token(username=usuario, role=permiso)}"}

    activo = await client.get("/ventas/all", headers=cabecera("jefe", "SUPERADMIN"))
    borrado = await client.get("/ventas/all", headers=cabecera("victima", "SELLER"))

    # 204 y no 200: no hay ventas, y /ventas/all vacio da 204 como el Java.
    assert activo.status_code == 204
    assert borrado.status_code == 401
