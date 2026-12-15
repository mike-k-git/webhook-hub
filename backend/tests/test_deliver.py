import asyncio
import json
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest
import respx
from annotated_types import Ge, Le
from fastapi import status
from saq import Job
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings, settings
from app.models import Delivery, DeliveryStatus
from app.tasks import deliver
from tests.conftest import MakeEvent
from tests.fakes import ctx, fake_rng


async def _hang(_request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(3600)
    return httpx.Response(status.HTTP_200_OK)


async def test_successful_delivery(
    make_event: MakeEvent,
    respx_mock: respx.MockRouter,
    db_session: AsyncSession,
    sessionmaker_factory: async_sessionmaker[AsyncSession],
):
    event = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.pending,),
    )
    delivery_id = (
        await db_session.execute(
            select(Delivery.id).where(Delivery.event_id == event.id)
        )
    ).scalar_one()
    _ = respx_mock.route(method="POST", host="t.test").mock(
        return_value=httpx.Response(status.HTTP_200_OK, text="ok")
    )
    async with httpx.AsyncClient() as worker_client:
        await deliver(
            ctx(client=worker_client, sessionmaker=sessionmaker_factory),
            delivery_id=str(delivery_id),
        )
    async with sessionmaker_factory() as check:
        delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.id == delivery_id)
                .options(selectinload(Delivery.attempts))
            )
        ).scalar_one()
        assert delivery.status == DeliveryStatus.succeeded
        assert delivery.attempt_count == 1
        assert len(delivery.attempts) == 1
        assert delivery.attempts[0].response_status == status.HTTP_200_OK


async def test_failed_delivery(
    make_event: MakeEvent,
    respx_mock: respx.MockRouter,
    db_session: AsyncSession,
    sessionmaker_factory: async_sessionmaker[AsyncSession],
):
    event = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.pending,),
    )
    delivery_id = (
        await db_session.execute(
            select(Delivery.id).where(Delivery.event_id == event.id)
        )
    ).scalar_one()
    _ = respx_mock.route(method="POST", host="t.test").mock(
        return_value=httpx.Response(status.HTTP_500_INTERNAL_SERVER_ERROR, text="err")
    )
    async with httpx.AsyncClient() as worker_client:
        await deliver(
            ctx(client=worker_client, sessionmaker=sessionmaker_factory),
            delivery_id=str(delivery_id),
            rng=fake_rng,
        )
    async with sessionmaker_factory() as check:
        delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.event_id == event.id)
                .options(selectinload(Delivery.attempts))
            )
        ).scalar_one()
        assert delivery.next_attempt_at is not None
        assert delivery.next_attempt_at > datetime.now(UTC)
        assert delivery.status == DeliveryStatus.failed
        assert delivery.attempt_count == 1
        assert len(delivery.attempts) == 1
        assert (
            delivery.attempts[0].response_status
            == status.HTTP_500_INTERNAL_SERVER_ERROR
        )


async def test_timeout_delivery(
    make_event: MakeEvent,
    respx_mock: respx.MockRouter,
    db_session: AsyncSession,
    sessionmaker_factory: async_sessionmaker[AsyncSession],
):
    event = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.pending,),
    )
    delivery_id = (
        await db_session.execute(
            select(Delivery.id).where(Delivery.event_id == event.id)
        )
    ).scalar_one()
    _ = respx_mock.route(method="POST", host="t.test").mock(
        side_effect=httpx.TimeoutException
    )
    async with httpx.AsyncClient() as worker_client:
        await deliver(
            ctx(client=worker_client, sessionmaker=sessionmaker_factory),
            delivery_id=str(delivery_id),
            rng=fake_rng,
        )
    async with sessionmaker_factory() as check:
        delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.event_id == event.id)
                .options(
                    selectinload(Delivery.attempts), selectinload(Delivery.destination)
                )
            )
        ).scalar_one()
        assert delivery.next_attempt_at is not None
        assert delivery.next_attempt_at > datetime.now(UTC)
        assert delivery.status == DeliveryStatus.failed
        assert delivery.attempt_count == 1
        assert len(delivery.attempts) == 1
        assert delivery.attempts[0].error is not None
        call = cast(respx.models.Call, respx_mock.calls[0])
        assert str(call.request.url) == delivery.destination.url
        assert json.loads(call.request.content) == event.payload


async def test_deadline_records_an_attempt(
    make_event: MakeEvent,
    db_session: AsyncSession,
    respx_mock: respx.MockRouter,
    sessionmaker_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
):
    event = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.pending,),
    )
    delivery_id = (
        await db_session.execute(
            select(Delivery.id).where(Delivery.event_id == event.id)
        )
    ).scalar_one()
    monkeypatch.setattr(settings, "send_deadline_seconds", 0.05)
    _ = respx_mock.route(method="POST", host="t.test").mock(side_effect=_hang)
    async with asyncio.timeout(5):
        async with httpx.AsyncClient() as worker_client:
            await deliver(
                ctx(client=worker_client, sessionmaker=sessionmaker_factory),
                delivery_id=str(delivery_id),
                rng=fake_rng,
            )
    async with sessionmaker_factory() as check:
        delivery = (
            await check.execute(
                select(Delivery)
                .where(Delivery.event_id == event.id)
                .options(selectinload(Delivery.attempts))
            )
        ).scalar_one()
        assert delivery.status == DeliveryStatus.failed
        assert delivery.attempt_count == 1
        assert len(delivery.attempts) == 1
        assert delivery.attempts[0].error == "no complete response in 0.05 s"
        assert delivery.attempts[0].response_status is None


def test_the_bounds_keep_the_order_of_the_limits():
    job_timeout = Job(function="deliver").timeout
    deadline_metadata = cast(
        list[object], Settings.model_fields["send_deadline_seconds"].metadata
    )
    highest_deadline = next(m.le for m in deadline_metadata if isinstance(m, Le))
    lease_metadata = cast(list[object], Settings.model_fields["lease"].metadata)
    lowest_lease = next(m.ge for m in lease_metadata if isinstance(m, Ge))
    assert highest_deadline <= job_timeout - 1
    assert lowest_lease >= job_timeout + 1
