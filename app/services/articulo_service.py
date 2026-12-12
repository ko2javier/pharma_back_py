# app/services/articulo_service.py
import random
from collections.abc import Sequence
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.articulo_model import Articulos
from app.repositories.articulo_repository import ArticuloRepository
from app.schemas.articulo_schema import ArticuloCreate, ArticuloUpdate
from app.services.outbox_service import OutboxService

# Las excepciones del paso 8. Sustituyen a los ValueError que había aquí: el
# servicio ya no tiene que pensar en códigos HTTP (no sabe nada de HTTP, igual
# que el @Service del Java), y el controlador se queda sin un solo try/except
# porque handlers.py las traduce sola. Es lo que hacía @RestControllerAdvice.
from app.exceptions.custom import (
    InsufficientStockException,
    ResourceNotFoundException,
)


class ArticuloService:

    @staticmethod
    def _evento_stock(session: AsyncSession, articulo: Articulos, anterior: int, motivo: str,
                      username: str, client_ip: str) -> None:
        """NUEVO (2026-12-12). Anade un stock.changed a la outbox, sin commit.

        Las cantidades son ABSOLUTAS (antes y despues), no un delta: si un
        evento se pierde o llega tarde, el siguiente deja el stock bien igual.
        """
        OutboxService.anadir(
            session,
            event_type="stock.changed",
            clave=articulo.codigo,
            username=username,
            client_ip=client_ip,
            data={
                "codigo": articulo.codigo,
                "cantidad_anterior": anterior,
                "cantidad_nueva": articulo.cantidad,
                "motivo": motivo,
            },
        )

    @staticmethod
    async def get_all(session: AsyncSession) -> Sequence[Articulos]:
        return await ArticuloRepository.find_all(session)

    @staticmethod
    async def search_by_keyword(session: AsyncSession, keyword: str) -> Sequence[Articulos]:
        return await ArticuloRepository.find_by_nombre_containing(session, keyword)

    # ANTES (hasta el 12/12/2026): async def update_stock_batch(session, updates)
    # Ahora recibe tambien quien llama y su IP, que van en el sobre del evento.
    @staticmethod
    async def update_stock_batch(session: AsyncSession, updates: list[ArticuloUpdate],
                                 username: str = "unknown", client_ip: str = "unknown") -> list[Articulos]:
        """
        Equivalente al @Transactional.
        En FastAPI con SQLAlchemy, la sesión ya es una transacción abierta.
        Si algo falla (raise ValueError), la petición HTTP devolverá un error y
        el commit() nunca se ejecutará, haciendo un rollback automático de todo el lote.
        """
        articulos_actualizados = []

        for update in updates:
            articulo = await ArticuloRepository.find_by_codigo(session, update.codigo)

            # TU VERSIÓN (obsoleta — un solo raise para dos motivos distintos):
            #     if not articulo or articulo.cantidad < update.cantidad_vendida:
            #         raise ValueError(f"Artículo no encontrado o cantidad insuficiente: {update.codigo}")
            #
            # Es la traducción literal del Java (ArticuloService.java:38-40), pero
            # allí daba igual porque los dos casos acababan en el mismo 500. Aquí
            # sí importa: "no existe" es un 404 y "no hay stock" un 409, y no se
            # puede distinguir después si vienen en la misma excepción.
            if not articulo:
                raise ResourceNotFoundException(f"Artículo no encontrado: {update.codigo}")
            if articulo.cantidad < update.cantidad_vendida:
                raise InsufficientStockException(
                    f"Stock insuficiente de {articulo.nombre}: "
                    f"quedan {articulo.cantidad} y se piden {update.cantidad_vendida}"
                )

            anterior = articulo.cantidad
            articulo.cantidad -= update.cantidad_vendida
            # NUEVO (2026-12-12): un stock.changed por articulo, en el mismo
            # commit que el descuento. Motivo "venta" porque esta puerta solo la
            # llama el carrito (ver el comentario del endpoint).
            ArticuloService._evento_stock(session, articulo, anterior, "venta", username, client_ip)
            articulos_actualizados.append(articulo)

        await session.commit()
        return articulos_actualizados

    # ANTES (hasta el 12/12/2026): async def update_item(session, cambios)
    # Ahora recibe tambien quien llama y su IP, para los eventos.
    @staticmethod
    async def update_item(session: AsyncSession, cambios: ArticuloUpdate,
                          username: str = "unknown", client_ip: str = "unknown") -> Articulos:
        articulo = await ArticuloRepository.find_by_codigo(session, cambios.codigo)
        if not articulo:
            # OBSOLETO: raise ValueError(f"Artículo no encontrado: {cambios.codigo}")
            raise ResourceNotFoundException(f"Artículo no encontrado: {cambios.codigo}")

        # NUEVO (2026-12-12): guardamos lo de antes para saber que cambio de
        # verdad. Si el formulario manda lo mismo que ya habia, no hay evento.
        cantidad_anterior = articulo.cantidad
        precio_anterior = articulo.precio

        articulo.cantidad = cambios.cantidad
        articulo.precio = cambios.precio

        if articulo.cantidad != cantidad_anterior:
            ArticuloService._evento_stock(session, articulo, cantidad_anterior, "ajuste", username, client_ip)
        # Solo el precio: es lo unico de article.updated que este endpoint
        # cambia (nombre y categoria llegan en el DTO pero no se aplican).
        if articulo.precio != precio_anterior:
            OutboxService.anadir(
                session,
                event_type="article.updated",
                clave=articulo.codigo,
                username=username,
                client_ip=client_ip,
                data={"id": articulo.id, "codigo": articulo.codigo, "precio": articulo.precio},
            )

        await session.commit()
        return articulo

    @staticmethod
    async def _generar_codigo_unico(session: AsyncSession) -> str:
        """Método privado (indicado por el guion bajo) para generar el EAN13 aleatorio"""
        while True:
            # Genera un número aleatorio de hasta 13 dígitos
            numero_aleatorio = random.randint(0, 9999999999999)
            # Formatea con ceros a la izquierda (ej: 0001234567890)
            codigo = f"{numero_aleatorio:013d}"

            # Verificamos si ya existe
            # LO VIEJO: existe = await ArticuloRepository.find_by_codigo(session, codigo)
            #
            # find_by_codigo filtra enabled=True desde el borrado logico, asi que
            # daria por libre el codigo de un articulo retirado, que la UNIQUE
            # KEY sigue contando -> IntegrityError en el INSERT. codigo_en_uso
            # mira todas las filas.
            if not await ArticuloRepository.codigo_en_uso(session, codigo):
                return codigo

    # ANTES (hasta el 12/12/2026): async def insertar_articulo(session, insert_dto)
    # Ahora recibe tambien quien llama y su IP, para el evento.
    @staticmethod
    async def insertar_articulo(session: AsyncSession, insert_dto: ArticuloCreate,
                                username: str = "unknown", client_ip: str = "unknown") -> Articulos:
        codigo = await ArticuloService._generar_codigo_unico(session)

        nuevo_articulo = Articulos(
            nombre=insert_dto.nombre,
            categoria=insert_dto.categoria,
            precio=insert_dto.precio,
            cantidad=insert_dto.cantidad,
            codigo=codigo,
            aemps_code=insert_dto.aemps_code,
            laboratorio=insert_dto.laboratorio
        )

        # save() hace flush: nuevo_articulo.id ya existe para el evento.
        await ArticuloRepository.save(session, nuevo_articulo)
        # NUEVO (2026-12-12): la cantidad inicial va aqui dentro, no en un stock.changed.
        OutboxService.anadir(
            session,
            event_type="article.created",
            clave=nuevo_articulo.codigo,
            username=username,
            client_ip=client_ip,
            data={
                "id": nuevo_articulo.id,
                "codigo": nuevo_articulo.codigo,
                "nombre": nuevo_articulo.nombre,
                "categoria": nuevo_articulo.categoria,
                "precio": nuevo_articulo.precio,
                "cantidad": nuevo_articulo.cantidad,
            },
        )
        await session.commit()
        return nuevo_articulo

    @staticmethod
    async def get_by_id(session: AsyncSession, articulo_id: int) -> Articulos | None:
        return await ArticuloRepository.find_by_id(session, articulo_id)

    # ANTES (hasta el 12/12/2026): async def delete_articulo_by_id(session, articulo_id)
    # Ahora recibe tambien quien llama y su IP, para el evento.
    @staticmethod
    async def delete_articulo_by_id(session: AsyncSession, articulo_id: int,
                                    username: str = "unknown", client_ip: str = "unknown") -> None:
        """Borrado logico: pone enabled=False, no hace un DELETE fisico.

        Igual que delete_user_by_id. El DELETE de verdad se llevaba todas las
        ventas del articulo por fk_articulos_ventas (ON DELETE CASCADE). Con
        enabled=False desaparece de todas las lecturas y su historial se queda.

        find_by_id ya filtra los retirados, asi que un None cubre los dos
        casos -- no existe, o ya estaba retirado -- y los dos son 404. Por eso
        borrar dos veces lo mismo da 404 la segunda, y no vuelve a escribir
        DELETE_PRODUCT en el activity_log.
        """
        # LO VIEJO (DELETE fisico, arrastraba las ventas por el cascade):
        #     existe = await ArticuloRepository.exists_by_id(session, articulo_id)
        #     if not existe:
        #         raise ResourceNotFoundException(...)
        #     await ArticuloRepository.delete_by_id(session, articulo_id)
        #     await session.commit()
        articulo = await ArticuloRepository.find_by_id(session, articulo_id)
        if not articulo:
            raise ResourceNotFoundException(f"Artículo no encontrado con id: {articulo_id}")

        articulo.enabled = False
        # NUEVO (2026-12-12): article.retired (borrado logico), en el mismo commit.
        OutboxService.anadir(
            session,
            event_type="article.retired",
            clave=articulo.codigo,
            username=username,
            client_ip=client_ip,
            data={"id": articulo.id, "codigo": articulo.codigo, "nombre": articulo.nombre},
        )
        await session.commit()

    # ANTES (hasta el 12/12/2026): async def link_aemps(session, articulo_id, aemps_code, laboratorio)
    # Ahora recibe tambien quien llama y su IP, para el evento.
    @staticmethod
    async def link_aemps(session: AsyncSession, articulo_id: int, aemps_code: str, laboratorio: str,
                         username: str = "unknown", client_ip: str = "unknown") -> Articulos:
        articulo = await ArticuloRepository.find_by_id(session, articulo_id)
        if not articulo:
            # OBSOLETO: raise ValueError(f"Artículo no encontrado con id: {articulo_id}")
            raise ResourceNotFoundException(f"Artículo no encontrado con id: {articulo_id}")

        articulo.aemps_code = aemps_code
        articulo.laboratorio = laboratorio

        # NUEVO (2026-12-12): article.aemps_linked, en el mismo commit.
        OutboxService.anadir(
            session,
            event_type="article.aemps_linked",
            clave=articulo.codigo,
            username=username,
            client_ip=client_ip,
            data={
                "id": articulo.id,
                "codigo": articulo.codigo,
                "aemps_code": aemps_code,
                "laboratorio": laboratorio,
            },
        )

        await session.commit()
        return articulo