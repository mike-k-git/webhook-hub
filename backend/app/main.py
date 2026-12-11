from collections.abc import Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from saq import Queue

from app.config import settings
from app.routers import config, deliveries, destinations, events, ingest, routes


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.queue = Queue.from_url(str(settings.redis_dsn))
    try:
        yield
    finally:
        await app.state.queue.disconnect()


app = FastAPI(title="webhook-hub", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def request_validation_error(_request: Request, exc: RequestValidationError):
    exc_errors: Sequence[dict[str, object]] = exc.errors()
    errors = [{k: v for k, v in error.items() if k != "input"} for error in exc_errors]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=jsonable_encoder({"detail": errors}),
    )


app.include_router(config.router)
app.include_router(ingest.router)
app.include_router(events.router)
app.include_router(destinations.router)
app.include_router(routes.router)
app.include_router(deliveries.router)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
