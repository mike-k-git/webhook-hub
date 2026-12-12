from typing import Literal, TypedDict

import httpx
from pydantic import TypeAdapter


class SourceResponseBody(TypedDict):
    id: str
    name: str
    created_at: str


class IngestAckResponseBody(TypedDict):
    event_id: str


class EventResponseBody(TypedDict):
    id: str
    source_id: str
    event_type: str | None
    idempotency_key: str
    received_at: str


class DestinationResponseBody(TypedDict):
    id: str
    name: str
    url: str
    active: bool
    created_at: str


class AttemptResponseBody(TypedDict):
    attempt_number: int
    response_status: int | None
    response_body: str | None
    error: str | None
    duration_ms: int
    attempted_at: str


DeliveryStatusResponseBody = Literal[
    "pending", "delivering", "succeeded", "failed", "dead_letter"
]


class DeliveryResponseBody(TypedDict):
    id: str
    destination_id: str
    status: DeliveryStatusResponseBody
    attempt_count: int
    next_attempt_at: str | None
    created_at: str
    updated_at: str
    attempts: list[AttemptResponseBody]


class EventDetailResponseBody(TypedDict):
    id: str
    source_id: str
    event_type: str | None
    idempotency_key: str
    received_at: str
    payload: dict[str, object]
    headers: dict[str, str]
    deliveries: list[DeliveryResponseBody]


class RollupResponseBody(TypedDict):
    total: int
    counts_by_status: dict[str, int]


class EventListItemResponseBody(TypedDict):
    id: str
    source_id: str
    event_type: str | None
    idempotency_key: str
    received_at: str
    rollup: RollupResponseBody


class EventListResponseBody(TypedDict):
    items: list[EventListItemResponseBody]
    next_cursor: str | None


class DeliveryInboxItemResponseBody(TypedDict):
    delivery: DeliveryResponseBody
    event: EventResponseBody


def read[T](r: httpx.Response, body: type[T]) -> T:
    return TypeAdapter(body).validate_json(r.content, strict=True, extra="forbid")
