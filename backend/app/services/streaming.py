"""Issue and consume single-use credentials for incident event streams."""

from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

from pydantic import BaseModel
from redis.exceptions import RedisError

from app.core.exceptions import AuthenticationError, ExternalServiceError
from app.core.redis import get_redis_client
from app.models.user import User
from app.schemas.auth import StreamingTicketResponse

TICKET_LIFETIME_SECONDS = 60


class StreamingIdentity(BaseModel):
    user_id: UUID
    organization_id: UUID


def _ticket_key(incident_id: UUID, ticket: str) -> str:
    digest = sha256(ticket.encode()).hexdigest()
    return f"opspilot:streaming:{incident_id}:{digest}"


async def issue_streaming_ticket(user: User, incident_id: UUID) -> StreamingTicketResponse:
    ticket = "st_" + token_urlsafe(32)
    identity = StreamingIdentity(user_id=user.id, organization_id=user.organization_id)
    try:
        await get_redis_client().set(
            _ticket_key(incident_id, ticket),
            identity.model_dump_json(),
            ex=TICKET_LIFETIME_SECONDS,
        )
    except RedisError as exc:
        raise ExternalServiceError("Streaming tickets are temporarily unavailable.") from exc
    return StreamingTicketResponse(ticket=ticket, expires_in=TICKET_LIFETIME_SECONDS)


async def consume_streaming_ticket(ticket: str, incident_id: UUID) -> StreamingIdentity:
    """Return the identity once. The stream must authorize access under that tenant."""
    try:
        identity = await get_redis_client().getdel(_ticket_key(incident_id, ticket))
    except RedisError as exc:
        raise ExternalServiceError("Streaming tickets are temporarily unavailable.") from exc
    if identity is None:
        raise AuthenticationError("Invalid or expired streaming ticket.")
    return StreamingIdentity.model_validate_json(identity)
