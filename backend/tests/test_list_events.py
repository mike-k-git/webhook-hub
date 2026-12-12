import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import status
from httpx import AsyncClient

from app.models import DeliveryStatus
from app.pagination import encode_cursor
from tests.conftest import MakeEvent
from tests.payloads import EventListResponseBody, SourceResponseBody, read


async def test_events_list_pagination(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
    )
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-03T00:05:23+04:00"),
    )
    events_1 = read(await client.get("/events?limit=2"), EventListResponseBody)
    assert events_1["next_cursor"] is not None
    assert len(events_1["items"]) == 2
    r = await client.get(f"/events?limit=2&cursor={events_1['next_cursor']}")
    events_2 = read(r, EventListResponseBody)
    assert events_2["next_cursor"] is None
    assert len(events_2["items"]) == 1
    ids1 = {i["id"] for i in events_1["items"]}
    ids2 = {i["id"] for i in events_2["items"]}
    assert ids1.isdisjoint(ids2)
    assert len(ids1 | ids2) == 3
    assert events_1["items"][0]["received_at"] == "2011-11-03T20:05:23Z"


async def test_events_rollups(client: AsyncClient, make_event: MakeEvent):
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
    events = read(await client.get("/events"), EventListResponseBody)
    assert events["next_cursor"] is None
    assert len(events["items"]) == 2
    assert events["items"][0]["rollup"]["total"] == 3
    assert (
        events["items"][0]["rollup"]["counts_by_status"][DeliveryStatus.succeeded] == 2
    )
    assert (
        events["items"][0]["rollup"]["counts_by_status"][DeliveryStatus.dead_letter]
        == 1
    )
    assert events["items"][1]["rollup"]["total"] == 0
    assert events["items"][1]["rollup"]["counts_by_status"] == {}


async def test_filter_source(client: AsyncClient, make_event: MakeEvent, source: str):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(
            DeliveryStatus.succeeded,
            DeliveryStatus.succeeded,
            DeliveryStatus.dead_letter,
        ),
    )
    _ = await make_event(
        source_id=uuid.UUID(src_id),
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(
            DeliveryStatus.succeeded,
            DeliveryStatus.succeeded,
            DeliveryStatus.dead_letter,
        ),
    )
    events = read(await client.get(f"/events?source={source}"), EventListResponseBody)
    assert events["next_cursor"] is None
    assert len(events["items"]) == 1


async def test_filter_delivery_status(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.succeeded, DeliveryStatus.delivering),
    )
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.delivering,),
    )
    r = await client.get(f"/events?status={DeliveryStatus.succeeded.value}")
    events = read(r, EventListResponseBody)
    assert events["next_cursor"] is None
    assert len(events["items"]) == 1
    assert events["items"][0]["rollup"]["total"] == 2
    assert (
        events["items"][0]["rollup"]["counts_by_status"][DeliveryStatus.succeeded] == 1
    )
    assert (
        events["items"][0]["rollup"]["counts_by_status"][DeliveryStatus.delivering] == 1
    )


async def test_unknown_source(client: AsyncClient, make_event: MakeEvent):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00"),
        statuses=(DeliveryStatus.succeeded, DeliveryStatus.delivering),
    )
    r = await client.get("/events?source=test_unknown_source")
    events = read(r, EventListResponseBody)
    assert events["next_cursor"] is None
    assert len(events["items"]) == 0


async def test_invalid_cursor(client: AsyncClient):
    r = await client.get("/events?cursor=fakecursor")
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert r.json()["detail"] == "invalid cursor"


async def test_source_filter_rejects_nul(client: AsyncClient):
    r = await client.get("/events?source=a%00b")
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert r.json()["detail"][0]["loc"] == ["query", "source"]


async def test_source_filter_long_name_is_unknown(client: AsyncClient):
    r = await client.get("/events?source=" + "a" * 256)
    assert r.status_code == status.HTTP_200_OK
    assert r.json()["items"] == []


@pytest.mark.parametrize("limit", [0, -1, -2])
async def test_events_rejects_limit_below_one(
    client: AsyncClient, make_event: MakeEvent, limit: int
):
    _ = await make_event(
        received_at=datetime.fromisoformat("2011-11-04T00:05:23+04:00")
    )
    assert (
        await client.get(f"/events?limit={limit}")
    ).status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    "ts",
    [
        datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=23, minutes=59))),
        datetime(
            9999, 12, 31, 23, 59, 59, tzinfo=timezone(-timedelta(hours=23, minutes=59))
        ),
    ],
    ids=["year 1 +23:59", "year 9999 -23:59"],
)
async def test_cursor_outside_utc_range(client: AsyncClient, ts: datetime):
    token = encode_cursor(ts, uuid.UUID("e43109e8-dc22-4d3d-94fd-a9d116120475"))
    r = await client.get(f"/events?cursor={token}")
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert r.json()["detail"] == "invalid cursor"
