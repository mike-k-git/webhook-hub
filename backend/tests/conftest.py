import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Protocol

import pytest
import pytest_asyncio
from fastapi import status
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db import Base
from app.deps import get_queue, get_session
from app.main import app
from app.models import (
    Delivery,
    DeliveryAttempt,
    DeliveryStatus,
    Destination,
    Event,
    Source,
)
from app.security import sign
from tests.fakes import FakeQueue

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]


@pytest_asyncio.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as session:
        yield session


@pytest_asyncio.fixture
async def sessionmaker_factory(
    db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def client(db_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    maker = async_sessionmaker(db_engine, expire_on_commit=False)

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    override_get_queue = FakeQueue()

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_queue] = lambda: override_get_queue
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


SECRET = "secret_test"


class Signed(Protocol):
    def __call__(
        self, body: dict[str, object], *, secret: str = ..., key: str | None = ...
    ) -> tuple[bytes, dict[str, str]]: ...


@pytest.fixture
def signed() -> Signed:
    def _make(
        body: dict[str, object], *, secret: str = SECRET, key: str | None = None
    ) -> tuple[bytes, dict[str, str]]:
        raw = json.dumps(body).encode()
        headers = {
            "X-Webhook-Signature": sign(secret, raw),
            "Content-Type": "application/json",
        }
        if key is not None:
            headers["Idempotency-Key"] = key
        return raw, headers

    return _make


@pytest_asyncio.fixture
async def source(client: AsyncClient) -> str:
    r = await client.post(
        "/sources", json={"name": "stripe-test", "signing_secret": SECRET}
    )
    assert r.status_code == status.HTTP_201_CREATED
    return "stripe-test"


class MakeEvent(Protocol):
    async def __call__(
        self,
        *,
        source_id: uuid.UUID | None = ...,
        received_at: datetime,
        statuses: Sequence[DeliveryStatus] = ...,
    ) -> Event: ...


@pytest_asyncio.fixture
async def make_event(db_session: AsyncSession) -> MakeEvent:
    src = Source(name="seed-src", signing_secret="x")
    dst = Destination(name="seed-dst", url="http://t.test/")
    db_session.add_all([src, dst])
    await db_session.flush()
    n = 0

    async def _make_event(
        *,
        source_id: uuid.UUID | None = None,
        received_at: datetime,
        statuses: Sequence[DeliveryStatus] = (),
    ) -> Event:
        nonlocal n
        n += 1
        event = Event(
            source_id=source_id or src.id,
            received_at=received_at,
            idempotency_key=f"k{n}",
            payload={},
            headers={},
        )
        db_session.add(event)
        await db_session.flush()
        for s in statuses:
            db_session.add(
                Delivery(
                    event_id=event.id,
                    destination_id=dst.id,
                    status=s,
                    next_attempt_at=received_at,
                )
            )
        await db_session.commit()
        return event

    return _make_event


class MakeDelivery(Protocol):
    async def __call__(
        self,
        *,
        status: DeliveryStatus,
        next_attempt_at: datetime | None,
        attempt_count: int,
        updated_at: datetime | None = ...,
        locked_until: datetime | None = ...,
    ) -> Delivery: ...


@pytest_asyncio.fixture
async def make_delivery(db_session: AsyncSession) -> MakeDelivery:
    src = Source(name="mk-seed-src", signing_secret="x")
    dst = Destination(name="mk-seed-dst", url="http://t.test/")
    db_session.add_all([src, dst])
    await db_session.flush()

    n = 0

    async def _make_delivery(
        *,
        status: DeliveryStatus,
        next_attempt_at: datetime | None,
        attempt_count: int,
        updated_at: datetime | None = None,
        locked_until: datetime | None = None,
    ) -> Delivery:
        nonlocal n
        n += 1
        event = Event(
            source_id=src.id,
            idempotency_key=f"k{n}",
            payload={},
            headers={},
        )
        db_session.add(event)
        await db_session.flush()
        delivery = Delivery(
            event_id=event.id,
            destination_id=dst.id,
            status=status,
            next_attempt_at=next_attempt_at,
            attempt_count=attempt_count,
            updated_at=updated_at or datetime.now(UTC),
            locked_until=locked_until,
        )
        db_session.add(delivery)
        await db_session.flush()

        if status is not DeliveryStatus.pending:
            attempt = DeliveryAttempt(
                delivery_id=delivery.id,
                attempt_number=1,
                response_status=None,
                response_body=None,
                error=None,
                duration_ms=0,
            )
            db_session.add(attempt)

        await db_session.commit()
        return delivery

    return _make_delivery
