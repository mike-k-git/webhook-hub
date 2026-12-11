import hashlib
import logging
from datetime import UTC, datetime
from typing import Annotated, cast

import pydantic_core
from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import JsonValue, StringConstraints, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import DataError, IntegrityError

from app.deps import QueueDep, SessionDep
from app.models import Delivery, Event, Route, Source
from app.schemas import IngestAck, PgStr
from app.security import verify

router = APIRouter(prefix="/ingest", tags=["ingest"])

logger = logging.getLogger(__name__)

Max255Str = Annotated[str, StringConstraints(max_length=255)]

_BODY = TypeAdapter(dict[str, JsonValue])
_TYPE = TypeAdapter(Max255Str)


def _handle_error(source: str, raw: bytes, cause: str, sqlstate: str | None = None):
    logger.warning(
        "source: %s, cause: %s, sha256: %s, sqlstate: %s",
        source,
        cause,
        hashlib.sha256(raw).hexdigest(),
        sqlstate,
    )
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=cause)


@router.post(
    "/{source_name}",
    response_model=IngestAck,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest(
    source_name: PgStr,
    request: Request,
    session: SessionDep,
    queue: QueueDep,
    response: Response,
    x_webhook_signature: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(max_length=255)] = None,
) -> IngestAck:
    raw = await request.body()

    source = (
        await session.execute(select(Source).where(Source.name == source_name))
    ).scalar_one_or_none()
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="unknown source")

    if not verify(source.signing_secret, raw, x_webhook_signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="invalid signature")

    key = idempotency_key or hashlib.sha256(raw).hexdigest()
    source_id = source.id

    try:
        value = cast(object, pydantic_core.from_json(raw))
    except ValueError as exc:
        raise _handle_error(source_name, raw, "invalid JSON body") from exc
    try:
        payload = _BODY.validate_python(value)
    except ValidationError as exc:
        raise _handle_error(source_name, raw, "JSON body must be an object") from exc
    try:
        event_type = _TYPE.validate_python(payload.get("type"))
    except ValidationError:
        event_type = None
    event = Event(
        source_id=source_id,
        idempotency_key=key,
        event_type=event_type,
        payload=payload,
        headers=dict(request.headers),
    )
    session.add(event)
    try:
        await session.flush()
    except DataError as exc:
        await session.rollback()
        sqlstate = getattr(exc.orig, "sqlstate", None)
        raise _handle_error(
            source_name, raw, "JSON body cannot be stored", sqlstate
        ) from exc
    except IntegrityError:
        await session.rollback()
        existing = (
            await session.execute(
                select(Event).where(
                    Event.source_id == source_id,
                    Event.idempotency_key == key,
                )
            )
        ).scalar_one()
        response.status_code = status.HTTP_200_OK
        return IngestAck(event_id=existing.id)

    destination_ids = (
        (
            await session.execute(
                select(Route.destination_id).where(Route.source_id == source_id)
            )
        )
        .scalars()
        .all()
    )

    now = datetime.now(UTC)
    deliveries: list[Delivery] = []
    for dest_id in destination_ids:
        delivery = Delivery(
            event_id=event.id, destination_id=dest_id, next_attempt_at=now
        )
        deliveries.append(delivery)
        session.add(delivery)

    await session.commit()

    try:
        for delivery in deliveries:
            _ = await queue.enqueue("deliver", delivery_id=str(delivery.id))
    except Exception:
        logger.warning("enqueue failed for event %s; sweeper will recover", event.id)
    return IngestAck(event_id=event.id)
