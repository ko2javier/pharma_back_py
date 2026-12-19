# app/services/venta_service.py
import uuid
from datetime import datetime
from collections.abc import Sequence
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.venta_model import Ventas
from app.models.venta_perdida_model import VentaPerdida
from app.models.venta_cancelada_model import VentaCancelada, CancellationStatus
# TU VERSIÓN:
#     from app.repositories.venta_repository import VentaRepository, VentaCanceladaRepository
# Funcionaba, porque las dos clases estaban en ese fichero. Eso era el bug.
from app.repositories.venta_repository import VentaRepository
from app.repositories.venta_cancelada_repository import VentaCanceladaRepository
from app.repositories.articulo_repository import ArticuloRepository
from app.schemas.venta_schema import TicketCreate
from app.services.articulo_service import ArticuloService
from app.services.outbox_service import OutboxService

# El paso 8. Sin esto, "venta no encontrada" sale como 500: ValueError no tiene
# handler registrado en handlers.py y acaba en el genérico.
from app.exceptions.custom import InsufficientStockException, ResourceNotFoundException


class VentaService:

    @staticmethod
    async def get_all(session: AsyncSession) -> Sequence[Ventas]:
        return await VentaRepository.find_all(session)

    @staticmethod
    async def get_all_by_username(session: AsyncSession, username: str) -> Sequence[Ventas]:
        return await VentaRepository.find_by_username(session, username)

    @staticmethod
    def _evento_venta(session: AsyncSession, venta: Ventas, ticket_id: uuid.UUID,
                      username: str, client_ip: str) -> None:
        """NUEVO (2026-12-12). Anade el sale.registered de UNA linea a la outbox.

        Va en la misma sesion que la venta, sin commit: el commit de quien
        llama guarda los dos juntos. venta.id ya existe porque save() hizo flush.
        """
        OutboxService.anadir(
            session,
            event_type="sale.registered",
            clave=venta.codigo,
            username=username,
            client_ip=client_ip,
            ticket_id=ticket_id,
            data={
                "venta_id": venta.id,
                "codigo": venta.codigo,
                "nameproducto": venta.nameproducto,
                "cantidad": venta.cantidad,
                "importe": venta.importe,
                "dnicliente": venta.dnicliente,
            },
        )

    @staticmethod
    async def registrar_ticket(session: AsyncSession, username: str, ticket: TicketCreate,
                               client_ip: str = "unknown") -> list[Ventas]:
        """NUEVO (2026-12-19). Vende y descuenta el stock en UN solo commit.

        Sustituye a las dos peticiones del carrito (POST /registrar/list y
        despues PUT /updateStock): si la segunda no llegaba, quedaba la venta
        hecha y el stock sin tocar.

        Cualquier excepcion sale sin llegar al commit() de abajo, y get_db()
        cierra la sesion deshaciendolo todo. El unico rollback escrito es el de
        la falta de stock, que ademas deja apuntada la venta perdida.
        """
        articulos = await ArticuloRepository.find_by_codigos_bloqueando(
            session, {linea.codigo for linea in ticket.lineas}
        )

        ahora = datetime.now()
        ticket_id = uuid.uuid4()
        nuevas_ventas = []

        for linea in ticket.lineas:
            articulo = articulos.get(linea.codigo)
            if articulo is None:
                raise ResourceNotFoundException(f"Artículo no encontrado: {linea.codigo}")
            if articulo.cantidad < linea.cantidad:
                # Las dos cosas, ANTES del rollback: despues, el articulo ya no
                # tiene sus datos en memoria.
                error = InsufficientStockException(
                    f"Stock insuficiente de {articulo.nombre}: "
                    f"quedan {articulo.cantidad} y se piden {linea.cantidad}"
                )
                perdida = VentaPerdida(codigo=articulo.codigo, pedidas=linea.cantidad,
                                       disponibles=articulo.cantidad)
                # Se deshace el ticket entero y despues se guarda, sola, la
                # venta perdida. Sin el rollback, este commit confirmaria
                # tambien las lineas anteriores del ticket. OJO: despues del
                # rollback, quien llama ya no puede leer current_user.username
                # (MissingGreenlet); hay que haberlo leido antes.
                await session.rollback()
                session.add(perdida)
                await session.commit()
                raise error

            anterior = articulo.cantidad
            # Dos lineas del mismo codigo comparten este objeto, asi que la
            # segunda ya ve lo que se llevo la primera.
            articulo.cantidad -= linea.cantidad

            venta = Ventas(
                fecha=ahora.date(),
                hora=ahora.time(),
                username=username,
                dnicliente=ticket.dnicliente,
                nameproducto=articulo.nombre,
                cantidad=linea.cantidad,
                importe=round(articulo.precio * linea.cantidad, 2),
                codigo=articulo.codigo,
            )
            # save() hace flush: da el id que necesita el evento, sin confirmar nada.
            await VentaRepository.save(session, venta)
            VentaService._evento_venta(session, venta, ticket_id, username, client_ip)
            ArticuloService._evento_stock(session, articulo, anterior, "venta", username, client_ip)
            nuevas_ventas.append(venta)

        await session.commit()
        return nuevas_ventas

    # ANTES (hasta el 12/12/2026): async def cancelar_venta(session, id_venta, username_responsable)
    # Ahora recibe tambien quien lo pide (token) y su IP, para los eventos.
    # No es lo mismo que username_responsable, que es quien FIRMA la cancelacion.
    @staticmethod
    async def cancelar_venta(session: AsyncSession, id_venta: int, username_responsable: str,
                             username: str = "unknown", client_ip: str = "unknown") -> None:
        """
        Equivalente a @Transactional. El AsyncSession de SQLAlchemy maneja la transacción:
        si algo falla antes del commit(), las dos escrituras se deshacen juntas.

        Matiz de tu redacción: el rollback no lo hace MySQL por su cuenta. Lo hace
        SQLAlchemy al salir del "async with" de get_db() sin haber llegado al
        commit() — cierra la sesión y manda ROLLBACK. MySQL sólo obedece.

        Desde el 2026-10-18 son TRES escrituras, no dos: también devuelve al
        stock lo vendido. Es una DESVIACIÓN DELIBERADA del Java
        (VentaService.java:87-107 no repone), decidida el 2026-10-12: manda la
        tarjeta del CV, que promete "restauración automática de stock". Las
        tres van en el mismo commit — si falla la cancelación, el stock no sube.
        """
        # 1. Buscamos la venta original
        venta_original = await VentaRepository.find_by_id(session, id_venta)
        if not venta_original:
            # TU VERSIÓN:
            #     # Más adelante el controlador atrapará esto y lanzará ResourceNotFoundException
            #     raise ValueError(f"Venta no encontrada con id: {id_venta}")
            #
            # Ese "más adelante el controlador lo atrapa" es el try/except que el
            # paso 8 quitó de los tres endpoints de artículos. El service no debe
            # saber de HTTP, pero sí debe lanzar la excepción que handlers.py sabe
            # traducir; ValueError no está registrada y cae en el handler genérico,
            # así que el cliente recibe un 500 donde toca 404.
            #
            # El Java aquí lanza RuntimeException("Venta no encontrada")
            # (VentaService.java:91) y da 500 de verdad. Desviación deliberada, la
            # misma que en artículos y usuarios.
            raise ResourceNotFoundException(f"Venta no encontrada con id: {id_venta}")

        # NUEVO (2026-10-18). Devolvemos al stock lo vendido, esté el artículo
        # activo o retirado: es lo mismo en los dos casos, sólo que el
        # retirado no se ve. Por eso find_by_codigo_incluso_retirados y no
        # find_by_codigo, que filtra enabled y diría que no existe.
        articulo = await ArticuloRepository.find_by_codigo_incluso_retirados(
            session, venta_original.codigo
        )
        if not articulo:
            # No puede pasar: fk_articulos_ventas obliga a que toda venta
            # apunte a un artículo que existe. Si pasa, la base está mal y se
            # quiere ver (500, rollback de todo), no cancelar sin reponer en
            # silencio. Por eso tampoco es un ResourceNotFoundException: un
            # 404 diría que el cliente pidió algo que no existe, y no es eso.
            raise RuntimeError(
                f"La venta {id_venta} apunta al código {venta_original.codigo}, "
                f"que no está en articulos"
            )
        cantidad_anterior = articulo.cantidad
        articulo.cantidad += venta_original.cantidad

        # 2. Copiamos los datos de la venta al registro de cancelación
        #
        # ANTES (hasta el 2026-11-28):
        #     nombre_producto=venta_original.nameproducto,
        # ventas.nameproducto admite NULL y ventas_canceladas.nombre_producto
        # no: una venta sin nombre no se podía cancelar (not_null_violation ->
        # 500, y nada se escribía). Decidido por Jabier el 28/11: se usa el
        # nombre del artículo, que ya está cargado arriba para reponer el stock
        # y existe siempre (la FK lo garantiza, aunque esté retirado). Con
        # strip(), una cadena vacía o de espacios cuenta como sin nombre: tampoco
        # es un nombre (el revisor vio que con un "or" a secas se guardaba '   ').
        # Si hay nombre, se guarda tal cual, sin recortarlo.
        tiene_nombre = bool((venta_original.nameproducto or "").strip())
        nombre_producto = venta_original.nameproducto if tiene_nombre else articulo.nombre
        cancelacion = VentaCancelada(
            nombre_producto=nombre_producto,
            cantidad=venta_original.cantidad,
            importe=venta_original.importe,
            responsable=username_responsable,
            fecha=datetime.now(),
            status=CancellationStatus.CANCELLED
        )

        # 3. Guardamos en el historial de cancelaciones
        await VentaCanceladaRepository.save(session, cancelacion)

        # 4. Eliminamos la venta de la tabla principal
        await VentaRepository.delete(session, venta_original)

        # NUEVO (2026-12-12): los dos eventos, ANTES del commit para que se
        # guarden con la cancelacion o no se guarde nada.
        # sale.cancelled va SIN ticket_id: la tabla ventas no lo guarda, asi que
        # no se puede dar el de la venta original. El worker no lo pide aqui
        # (proyecciones.py:56-71 solo usa venta_id).
        OutboxService.anadir(
            session,
            event_type="sale.cancelled",
            clave=venta_original.codigo,
            username=username,
            client_ip=client_ip,
            data={
                "venta_id": venta_original.id,
                "codigo": venta_original.codigo,
                "nameproducto": nombre_producto,
                "cantidad": venta_original.cantidad,
                "importe": venta_original.importe,
                "responsable": username_responsable,
            },
        )
        OutboxService.anadir(
            session,
            event_type="stock.changed",
            clave=articulo.codigo,
            username=username,
            client_ip=client_ip,
            data={
                "codigo": articulo.codigo,
                "cantidad_anterior": cantidad_anterior,
                "cantidad_nueva": articulo.cantidad,
                "motivo": "cancelacion",
            },
        )

        # 5. Confirmamos las tres operaciones (y los eventos) en la misma transacción
        await session.commit()
