# app/services/outbox_service.py
# Escribe eventos en la tabla outbox. NO hace commit: lo hace quien llama, asi
# el evento y el dato de negocio se guardan juntos o no se guarda ninguno.
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_model import Outbox

# Quien produce los eventos (campo "producer" del sobre, ver el contrato).
PRODUCTOR = "pharma-api-py"


class OutboxService:

    @staticmethod
    def anadir(
            session: AsyncSession,
            event_type: str,
            clave: str,
            username: str,
            client_ip: str,
            data: dict[str, Any],
            ticket_id: uuid.UUID | None = None,
    ) -> Outbox:
        """Anade una fila a la sesion, sin commit y sin flush."""
        event_id = uuid.uuid4()
        sobre = {
            "event_id": str(event_id),
            "event_type": event_type,
            # UTC CON zona. No se reutiliza fecha/hora del activity_log (hora local sin zona).
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "producer": PRODUCTOR,
            "username": username,
            "client_ip": client_ip,
            "ticket_id": str(ticket_id) if ticket_id else None,
            "data": data,
        }
        fila = Outbox(event_id=event_id, event_type=event_type, clave=clave, sobre=sobre)
        session.add(fila)
        return fila
