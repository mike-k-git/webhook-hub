FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /bin/

ENV PYTHONUNBUFFERED=1 UV_NO_DEV=1 UV_PYTHON_DOWNLOADS=never PATH=/app/.venv/bin:$PATH

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY app ./app

RUN uv sync --locked

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
