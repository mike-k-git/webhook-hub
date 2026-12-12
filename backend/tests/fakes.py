from datetime import UTC, datetime, timedelta
from typing import cast, override

import httpx
from fastapi import status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Delivery
from app.tasks import DeliveryResult, DeliverySnapshot, SendFn, WorkerContext, deliver


class FakeQueue:
    def __init__(self) -> None:
        self.enqueued: list[dict[str, object]] = []

    async def enqueue(self, _name: str, **kwargs: object) -> None:
        self.enqueued.append(kwargs)


class FakeRaisingQueue(FakeQueue):
    def __init__(self, fail_for: set[str], fail_all: bool = False) -> None:
        super().__init__()
        self.fail_for: set[str] = fail_for
        self.fail_all: bool = fail_all

    @override
    async def enqueue(self, name: str, **kwargs: object) -> None:
        if self.fail_all or kwargs["delivery_id"] in self.fail_for:
            raise RuntimeError
        await super().enqueue(name, **kwargs)


def send_fn(results: list[DeliveryResult], calls: list[DeliverySnapshot]) -> SendFn:
    async def _send_fn(
        _client: httpx.AsyncClient, snapshot: DeliverySnapshot
    ) -> DeliveryResult:
        calls.append(snapshot)
        return results.pop(0)

    return _send_fn


class FakeWorker:
    def __init__(self, queue: FakeQueue) -> None:
        self.queue: FakeQueue = queue


def ctx(
    *,
    queue: FakeQueue | None = None,
    client: httpx.AsyncClient | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
) -> WorkerContext:
    worker_context = {}
    if queue is not None:
        worker_context["worker"] = FakeWorker(queue)
    if client is not None:
        worker_context["client"] = client
    if sessionmaker is not None:
        worker_context["sessionmaker"] = sessionmaker
    return cast(WorkerContext, cast(object, worker_context))


def fail_result() -> DeliveryResult:
    return DeliveryResult(
        success=False,
        response_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        error=None,
        duration_ms=10,
    )


def ok_result() -> DeliveryResult:
    return DeliveryResult(
        success=True,
        response_status=status.HTTP_200_OK,
        response_body="",
        error=None,
        duration_ms=10,
    )


def reclaiming_send(
    sessionmaker_factory: async_sessionmaker[AsyncSession],
    delivery: Delivery,
    a_calls: list[DeliverySnapshot],
    b_calls: list[DeliverySnapshot],
) -> SendFn:
    async def a_send(
        client: httpx.AsyncClient, snapshot: DeliverySnapshot
    ) -> DeliveryResult:
        a_calls.append(snapshot)
        async with sessionmaker_factory() as s:
            _ = await s.execute(
                update(Delivery)
                .where(Delivery.id == delivery.id)
                .values(locked_until=datetime.now(UTC) - timedelta(seconds=1))
            )
            await s.commit()
        await deliver(
            ctx(client=client, sessionmaker=sessionmaker_factory),
            delivery_id=str(delivery.id),
            send_fn=send_fn([ok_result()], b_calls),
        )

        return fail_result()

    return a_send


def fake_rng(a: float, b: float) -> float:
    return b - a
