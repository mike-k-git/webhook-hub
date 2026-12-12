from fastapi import status
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Delivery, DeliveryAttempt
from tests.conftest import Signed
from tests.payloads import (
    DestinationResponseBody,
    EventDetailResponseBody,
    IngestAckResponseBody,
    SourceResponseBody,
    read,
)


async def _insert_delivery_attempt(db_session: AsyncSession):
    deliveries = (await db_session.execute(select(Delivery))).scalars().all()
    for delivery in deliveries:
        attempt = DeliveryAttempt(
            delivery_id=delivery.id, attempt_number=1, duration_ms=200
        )
        db_session.add(attempt)
    await db_session.commit()


async def test_delivery_and_attempts_in_response(
    client: AsyncClient, source: str, signed: Signed, db_session: AsyncSession
):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    r = await client.post("/destinations", json={"name": "d1", "url": "http://a.test"})
    d1 = read(r, DestinationResponseBody)["id"]
    r = await client.post("/routes", json={"source_id": src_id, "destination_id": d1})
    assert r.status_code == status.HTTP_201_CREATED
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    event_id = read(r, IngestAckResponseBody)["event_id"]
    await _insert_delivery_attempt(db_session)
    event_details = read(
        await client.get(f"/events/{event_id}"), EventDetailResponseBody
    )
    assert event_details["deliveries"][0]["attempts"][0]["attempt_number"] == 1
    assert event_details["deliveries"][0]["attempts"][0]["duration_ms"] == 200
