from datetime import UTC, datetime, timedelta

import httpx
from fastapi import status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import settings
from app.deps import get_queue
from app.main import app
from app.models import Delivery, DeliveryStatus
from app.tasks import (
    DeliveryResult,
    DeliverySnapshot,
    deliver,
    sweep,
)
from tests.conftest import Signed
from tests.fakes import FakeQueue, ctx, send_fn
from tests.payloads import (
    DestinationResponseBody,
    EventDetailResponseBody,
    IngestAckResponseBody,
    SourceResponseBody,
    read,
)


async def test_retry_loop(
    client: httpx.AsyncClient,
    source: str,
    sessionmaker_factory: async_sessionmaker[AsyncSession],
    signed: Signed,
):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    r = await client.post(
        "/destinations",
        json={
            "name": "test_dst",
            "url": "http://localhost:8000/docs/",
            "signing_secret": "secret",
        },
    )
    dst = read(r, DestinationResponseBody)["id"]
    r = await client.post(
        "/routes", json={"source_id": f"{src_id}", "destination_id": f"{dst}"}
    )
    assert r.status_code == status.HTTP_201_CREATED
    q = FakeQueue()
    app.dependency_overrides[get_queue] = lambda: q
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.get(f"/events/{event_id}")
    assert r2.status_code == status.HTTP_200_OK
    event_details = read(r2, EventDetailResponseBody)
    results: list[DeliveryResult] = [
        DeliveryResult(
            success=False,
            response_status=status.HTTP_401_UNAUTHORIZED,
            response_body="",
            error="error",
            duration_ms=10,
        ),
        DeliveryResult(
            success=True,
            response_status=status.HTTP_200_OK,
            response_body="",
            error=None,
            duration_ms=10,
        ),
    ]
    calls: list[DeliverySnapshot] = []
    async with httpx.AsyncClient() as worker_client:
        await deliver(
            ctx(client=worker_client, sessionmaker=sessionmaker_factory),
            delivery_id=str(event_details["deliveries"][0]["id"]),
            send_fn=send_fn(results, calls),
        )
    async with sessionmaker_factory() as check:
        updated_delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.id == event_details["deliveries"][0]["id"])
                .options(selectinload(Delivery.attempts))
            )
        ).scalar_one()
        assert updated_delivery.status == DeliveryStatus.failed
        assert updated_delivery.attempt_count == 1
        assert len(updated_delivery.attempts) == 1
        assert len(calls) == 1
        assert len(results) == 1
    async with sessionmaker_factory() as check:
        _ = await check.execute(
            update(Delivery)
            .values(
                next_attempt_at=datetime.now(UTC)
                - timedelta(seconds=settings.lease * 2)
            )
            .where(Delivery.id == event_details["deliveries"][0]["id"])
        )
        await check.commit()
    c = ctx(queue=q, sessionmaker=sessionmaker_factory)
    before = len(q.enqueued)
    await sweep(c)
    assert len(q.enqueued) == before + 1
    assert event_details["deliveries"][0]["id"] in {
        e["delivery_id"] for e in q.enqueued
    }
    async with httpx.AsyncClient() as worker_client:
        await deliver(
            ctx(client=worker_client, sessionmaker=sessionmaker_factory),
            delivery_id=str(event_details["deliveries"][0]["id"]),
            send_fn=send_fn(results, calls),
        )
    async with sessionmaker_factory() as check:
        updated_delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.id == event_details["deliveries"][0]["id"])
                .options(selectinload(Delivery.attempts))
            )
        ).scalar_one()
        assert updated_delivery.status == DeliveryStatus.succeeded
        assert updated_delivery.attempt_count == 2
        assert len(updated_delivery.attempts) == 2
        assert len(calls) == 2
        assert len(results) == 0
