import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Delivery
from tests.conftest import Signed
from tests.payloads import DestinationResponseBody, SourceResponseBody, read


async def _delivery_count(db_session: AsyncSession) -> int:
    return (
        await db_session.execute(select(func.count()).select_from(Delivery))
    ).scalar_one()


async def test_fanout_one_delivery_per_route(
    client: AsyncClient, source: str, signed: Signed, db_session: AsyncSession
):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    r = await client.post("/destinations", json={"name": "d1", "url": "http://a.test"})
    d1 = read(r, DestinationResponseBody)["id"]
    r = await client.post("/destinations", json={"name": "d2", "url": "http://b.test"})
    d2 = read(r, DestinationResponseBody)["id"]
    r = await client.post("/routes", json={"source_id": src_id, "destination_id": d1})
    assert r.status_code == status.HTTP_201_CREATED
    r = await client.post("/routes", json={"source_id": src_id, "destination_id": d2})
    assert r.status_code == status.HTTP_201_CREATED
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    assert await _delivery_count(db_session) == 2


async def test_duplicate_event_adds_no_deliveries(
    client: AsyncClient, source: str, signed: Signed, db_session: AsyncSession
):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    r = await client.post("/destinations", json={"name": "d1", "url": "http://a.test"})
    d1 = read(r, DestinationResponseBody)["id"]
    r = await client.post("/routes", json={"source_id": src_id, "destination_id": d1})
    assert r.status_code == status.HTTP_201_CREATED
    raw, headers = signed({"type": "x"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    r2 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r2.status_code == status.HTTP_200_OK
    assert await _delivery_count(db_session) == 1


async def test_no_routes_no_deliveries(
    client: AsyncClient, source: str, signed: Signed, db_session: AsyncSession
):
    raw, headers = signed({"type": "x"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    assert await _delivery_count(db_session) == 0


@pytest.mark.usefixtures("source")
async def test_duplicate_route_rejected(client: AsyncClient):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    r = await client.post("/destinations", json={"name": "d1", "url": "http://a.test"})
    d1 = read(r, DestinationResponseBody)["id"]
    r1 = await client.post("/routes", json={"source_id": src_id, "destination_id": d1})
    assert r1.status_code == status.HTTP_201_CREATED
    r2 = await client.post("/routes", json={"source_id": src_id, "destination_id": d1})
    assert r2.status_code == status.HTTP_409_CONFLICT


async def test_deactivate_destination(client: AsyncClient):
    r = await client.post("/destinations", json={"name": "d", "url": "http://a.test"})
    d = read(r, DestinationResponseBody)
    assert d["active"] is True
    r = await client.patch(f"/destinations/{d['id']}", json={"active": False})
    assert r.status_code == status.HTTP_200_OK
    assert r.json()["active"] is False
