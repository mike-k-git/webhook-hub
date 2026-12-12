from datetime import datetime

import pytest
from fastapi import status
from httpx import AsyncClient

from app.models import DeliveryStatus
from tests.conftest import MakeEvent
from tests.payloads import DeliveryInboxItemResponseBody, read


async def test_inbox_returns_only_dead_letter_deliveries(
    client: AsyncClient, make_event: MakeEvent
):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(
            DeliveryStatus.succeeded,
            DeliveryStatus.succeeded,
            DeliveryStatus.dead_letter,
        ),
    )
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    r = await client.get("/deliveries/dead_letter")
    inbox = read(r, list[DeliveryInboxItemResponseBody])
    assert len(inbox) == 1
    assert inbox[0]["delivery"]["status"] == "dead_letter"
    assert inbox[0]["event"]["idempotency_key"] == "k1"


async def test_empty_inbox(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
        statuses=(DeliveryStatus.delivering,),
    )
    _ = await make_event(
        statuses=(DeliveryStatus.pending,),
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    _ = await make_event(
        statuses=(DeliveryStatus.delivering,),
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    r = await client.get("/deliveries/dead_letter")
    inbox = read(r, list[DeliveryInboxItemResponseBody])
    assert len(inbox) == 0


async def test_inbox_limit(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
        statuses=(DeliveryStatus.dead_letter,),
    )
    _ = await make_event(
        statuses=(DeliveryStatus.dead_letter,),
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    r = await client.get("/deliveries/dead_letter?limit=1")
    inbox = read(r, list[DeliveryInboxItemResponseBody])
    assert len(inbox) == 1


async def test_inbox_sort(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
        statuses=(DeliveryStatus.dead_letter,),
    )
    _ = await make_event(
        statuses=(DeliveryStatus.dead_letter,),
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    r = await client.get("/deliveries/dead_letter")
    inbox = read(r, list[DeliveryInboxItemResponseBody])
    assert len(inbox) == 2
    assert inbox[0]["event"]["idempotency_key"] == "k2"
    assert inbox[1]["event"]["idempotency_key"] == "k1"


@pytest.mark.parametrize("limit", (0, -1))
async def test_inbox_rejects_limit_below_one(client: AsyncClient, limit: int):
    assert (
        await client.get(f"/deliveries/dead_letter?limit={limit}")
    ).status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
