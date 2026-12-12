import json

from fastapi import status
from httpx import AsyncClient

from tests.conftest import Signed
from tests.payloads import EventListResponseBody, read


async def test_same_key_twice_is_one_event(
    client: AsyncClient, source: str, signed: Signed
):
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    r1 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r1.status_code == status.HTTP_202_ACCEPTED
    r2 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r2.status_code == status.HTTP_200_OK
    assert r2.json()["event_id"] == r1.json()["event_id"]
    assert len(read(await client.get("/events"), EventListResponseBody)["items"]) == 1


async def test_identical_body_no_key_dedups(
    client: AsyncClient, source: str, signed: Signed
):
    raw, headers = signed({"type": "ping"})
    r1 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    r2 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r1.status_code == status.HTTP_202_ACCEPTED
    assert r2.status_code == status.HTTP_200_OK
    assert len(read(await client.get("/events"), EventListResponseBody)["items"]) == 1


async def test_bad_signature_rejected(client: AsyncClient, source: str):
    raw = json.dumps({"type": "x"}).encode()
    r = await client.post(
        f"/ingest/{source}",
        content=raw,
        headers={"X-Webhook-Signature": "bad-sig", "Content-Type": "application/json"},
    )
    assert r.status_code == status.HTTP_401_UNAUTHORIZED
    assert (await client.get("/events")).json()["items"] == []


async def test_missing_signature_rejected(client: AsyncClient, source: str):
    raw = json.dumps({"type": "x"}).encode()
    r = await client.post(
        f"/ingest/{source}",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == status.HTTP_401_UNAUTHORIZED
    assert (await client.get("/events")).json()["items"] == []


async def test_non_ascii_signature_rejected(client: AsyncClient, source: str):
    raw = json.dumps({"type": "x"}).encode()
    wrong = await client.post(
        f"/ingest/{source}",
        content=raw,
        headers={"X-Webhook-Signature": "bad-sig", "Content-Type": "application/json"},
    )
    r = await client.post(
        f"/ingest/{source}",
        content=raw,
        headers={b"X-Webhook-Signature": b"\xe9"},
    )
    assert r.status_code == status.HTTP_401_UNAUTHORIZED
    assert r.json() == wrong.json()
    assert (await client.get("/events")).json()["items"] == []
