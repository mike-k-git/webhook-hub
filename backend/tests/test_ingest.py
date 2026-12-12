import hashlib
import json
import logging

import pytest
from fastapi import status
from httpx import AsyncClient

from app.deps import get_queue
from app.main import app
from app.models import DeliveryStatus
from app.security import sign
from tests.conftest import SECRET, Signed
from tests.fakes import FakeQueue, FakeRaisingQueue
from tests.payloads import (
    DestinationResponseBody,
    EventDetailResponseBody,
    EventListResponseBody,
    IngestAckResponseBody,
    SourceResponseBody,
    read,
)


async def test_create_source_hides_secret(client: AsyncClient):
    r = await client.post(
        "/sources", json={"name": "stripe-test", "signing_secret": "secret"}
    )
    assert r.status_code == status.HTTP_201_CREATED
    body = read(r, SourceResponseBody)
    assert body["name"] == "stripe-test"
    assert "signing_secret" not in r.json()  # response schema must never leak it


async def test_ingest_then_list(client: AsyncClient, source: str, signed: Signed):
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r = await client.get("/events")
    assert r.status_code == status.HTTP_200_OK
    events = read(r, EventListResponseBody)["items"]
    assert len(events) == 1
    assert events[0]["id"] == event_id
    assert events[0]["event_type"] == "payment.succeeded"


async def test_ingest_unknown_source(client: AsyncClient):
    r = await client.post(
        "/ingest/unknown", json={"type": "x"}, headers={"idempotency-key": "k"}
    )
    assert r.status_code == status.HTTP_404_NOT_FOUND


async def _setup_routes(client: AsyncClient):
    src_id = read(await client.get("/sources"), list[SourceResponseBody])[0]["id"]
    dst = read(
        await client.post(
            "/destinations",
            json={
                "name": "test_dst",
                "url": "http://localhost:8000/docs/",
                "signing_secret": "secret",
            },
        ),
        DestinationResponseBody,
    )["id"]
    dst2 = read(
        await client.post(
            "/destinations",
            json={
                "name": "test_dst_2",
                "url": "http://localhost:8000/",
                "signing_secret": "secret_2",
            },
        ),
        DestinationResponseBody,
    )["id"]
    r = await client.post(
        "/routes", json={"source_id": f"{src_id}", "destination_id": f"{dst}"}
    )
    assert r.status_code == status.HTTP_201_CREATED
    r = await client.post(
        "/routes", json={"source_id": f"{src_id}", "destination_id": f"{dst2}"}
    )
    assert r.status_code == status.HTTP_201_CREATED


async def test_ingest_enqueue(client: AsyncClient, source: str, signed: Signed):
    await _setup_routes(client)
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    q = FakeQueue()
    app.dependency_overrides[get_queue] = lambda: q
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.get(f"/events/{event_id}")
    assert r2.status_code == status.HTTP_200_OK
    event_details = read(r2, EventDetailResponseBody)
    assert event_details["id"] == event_id
    assert {e["delivery_id"] for e in q.enqueued} == {
        event_details["deliveries"][0]["id"],
        event_details["deliveries"][1]["id"],
    }


async def test_ingest_failed_enqueue(client: AsyncClient, source: str, signed: Signed):
    await _setup_routes(client)
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    q = FakeRaisingQueue(fail_for=set(), fail_all=True)
    app.dependency_overrides[get_queue] = lambda: q
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.get(f"/events/{event_id}")
    assert r2.status_code == status.HTTP_200_OK
    event_details = read(r2, EventDetailResponseBody)
    assert event_details["id"] == event_id
    assert event_details["deliveries"][0]["status"] == DeliveryStatus.pending
    assert event_details["deliveries"][1]["status"] == DeliveryStatus.pending
    assert q.enqueued == []


async def test_ingest_no_enqueue_on_duplicate(
    client: AsyncClient, source: str, signed: Signed
):
    await _setup_routes(client)
    raw, headers = signed({"type": "payment.succeeded"}, key="evt_1")
    q = FakeQueue()
    app.dependency_overrides[get_queue] = lambda: q
    r = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.post(f"/ingest/{source}", content=raw, headers=headers)
    assert r2.status_code == status.HTTP_200_OK
    assert event_id == r2.json()["event_id"]
    r3 = await client.get(f"/events/{event_id}")
    assert r3.status_code == status.HTTP_200_OK
    event_details = read(r3, EventDetailResponseBody)
    assert event_details["id"] == event_id
    assert {e["delivery_id"] for e in q.enqueued} == {
        event_details["deliveries"][0]["id"],
        event_details["deliveries"][1]["id"],
    }
    assert len(q.enqueued) == 2


def _signature(raw: bytes):
    return {"X-Webhook-Signature": sign(SECRET, raw)}


DEEP = b'{"a": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"


@pytest.mark.parametrize(
    ("raw", "detail"),
    [
        (b"[1, 2, 3]", "JSON body must be an object"),
        (b'"abc"', "JSON body must be an object"),
        (b"5", "JSON body must be an object"),
        (b"null", "JSON body must be an object"),
        (b"true", "JSON body must be an object"),
        (b'["marker-9f3a"]', "JSON body must be an object"),
        (b"", "invalid JSON body"),
        (b"not json", "invalid JSON body"),
        (b'{"a": "\\ud800"}', "invalid JSON body"),
        (b'{"a": "\xff"}', "invalid JSON body"),
        (DEEP, "invalid JSON body"),
    ],
    ids=[
        "array",
        "string",
        "number",
        "null",
        "bool",
        "marker",
        "empty",
        "not json",
        "unicode",
        "hex",
        "deep",
    ],
)
async def test_ingest_rejects_body(
    client: AsyncClient,
    source: str,
    raw: bytes,
    detail: str,
    caplog: pytest.LogCaptureFixture,
):
    r = await client.post(f"/ingest/{source}", content=raw, headers=_signature(raw))
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert r.json() == {"detail": detail}
    r = await client.get("/events")
    assert r.status_code == status.HTTP_200_OK
    assert r.json()["items"] == []
    records = [rec for rec in caplog.records if rec.name == "app.routers.ingest"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert "marker-9f3a" not in records[0].message
    assert hashlib.sha256(raw).hexdigest() in records[0].message


@pytest.mark.parametrize(
    "raw",
    [
        (b"{}"),
        (b'{"type": null}'),
        (b'{"type": 123}'),
        (b'{"type": true}'),
        (b'{"type": 1.5}'),
        (b'{"type": {"a": 1}}'),
        (b'{"type": ["a"]}'),
        (b'{"type": "' + b"a" * 256 + b'"}'),
    ],
    ids=["empty", "null", "number", "bool", "float", "object", "array", "long"],
)
async def test_ingest_stores_null_event_type(
    client: AsyncClient, source: str, raw: bytes
):
    r = await client.post(f"/ingest/{source}", content=raw, headers=_signature(raw))
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.get(f"/events/{event_id}")
    assert r2.status_code == status.HTTP_200_OK
    assert r2.json()["event_type"] is None
    assert r2.json()["payload"] == json.loads(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b'{"type": ""}', ""),
        (b'{"type": "' + b"x" * 255 + b'"}', "x" * 255),
        (b'{"type": "' + bytes("é" * 255, "utf-8") + b'"}', "é" * 255),
    ],
    ids=["empty", "255 x", "255 é"],
)
async def test_ingest_keeps_event_type(
    client: AsyncClient, source: str, raw: bytes, expected: str
):
    r = await client.post(f"/ingest/{source}", content=raw, headers=_signature(raw))
    assert r.status_code == status.HTTP_202_ACCEPTED
    event_id = read(r, IngestAckResponseBody)["event_id"]
    r2 = await client.get(f"/events/{event_id}")
    assert r2.status_code == status.HTTP_200_OK
    assert r2.json()["event_type"] == expected


async def test_ingest_checks_signature_before_body(client: AsyncClient, source: str):
    raw = b"[1, 2, 3]"
    r = await client.post(
        f"/ingest/{source}", content=raw, headers=_signature(raw + b"1")
    )
    assert r.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize(
    ("raw", "sqlstate"),
    [
        (b'{"a": NaN}', "22P02"),
        (b'{"a": Infinity}', "22P02"),
        (b'{"a": 1e400}', "22P02"),
        (b'{"a": "\\u0000"}', "22P05"),
        (b'{"\\u0000": 1}', "22P05"),
        (b'{"type": "x\\u0000"}', "22021"),
    ],
    ids=[
        "NaN",
        "Infinity",
        "1e400",
        "nul value",
        "nul key",
        "nul type",
    ],
)
async def test_ingest_rejects_unstorable_body(
    client: AsyncClient,
    source: str,
    raw: bytes,
    sqlstate: str,
    caplog: pytest.LogCaptureFixture,
):
    r = await client.post(f"/ingest/{source}", content=raw, headers=_signature(raw))
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert r.json()["detail"] == "JSON body cannot be stored"
    r = await client.get("/events")
    assert r.status_code == status.HTTP_200_OK
    assert r.json()["items"] == []
    records = [rec for rec in caplog.records if rec.name == "app.routers.ingest"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert sqlstate in records[0].message
    assert hashlib.sha256(raw).hexdigest() in records[0].message


@pytest.mark.parametrize(
    "good_signature, unknown_source",
    [(True, False), (False, False), (True, True)],
    ids=["good signature", "bad signature", "unknown source"],
)
async def test_ingest_rejects_long_idempotency_key(
    client: AsyncClient, source: str, good_signature: bool, unknown_source: bool
):
    raw = b'{"type": "test"}'
    key = {"Idempotency-Key": "a" * 256}
    sig = _signature(raw) if good_signature else _signature(raw + b"1")
    source = "unknown" if unknown_source else source
    r = await client.post(f"/ingest/{source}", content=raw, headers=sig | key)
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert isinstance(r.json()["detail"], list)
    assert r.json()["detail"][0]["loc"] == ["header", "idempotency-key"]


async def test_ingest_accepts_idempotency_key_at_max_length(
    client: AsyncClient, source: str
):
    raw = b'{"type": "test"}'
    key = {"Idempotency-Key": "a" * 255}
    sig = _signature(raw)
    r = await client.post(f"/ingest/{source}", content=raw, headers=sig | key)
    assert r.status_code == status.HTTP_202_ACCEPTED


async def test_ingest_rejects_nul_in_source_name(client: AsyncClient):
    r = await client.post("/ingest/a%00b", content=b"{}")
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert r.json()["detail"][0]["loc"] == ["path", "source_name"]


async def test_ingest_long_source_name_is_unknown(client: AsyncClient):
    assert (
        await client.post("/ingest/" + "a" * 256)
    ).status_code == status.HTTP_404_NOT_FOUND
