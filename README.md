# webhook-hub

webhook-hub is a self-hosted router for webhooks. A *source* is a service that sends webhooks. A *destination* is a URL that receives them. The hub accepts a webhook from a source, verifies its signature and stores it. It then sends the JSON payload to each destination that a *route* connects to that source.

The hub does not acknowledge a webhook until Postgres holds it, together with one delivery row for each destination. If a delivery fails, the hub tries again with a growing delay. After the last failed attempt, the delivery goes to a dead-letter inbox, where the operator can inspect it and replay it.

## Features

- Signature verification with HMAC-SHA256 on the raw request bytes
- Deduplication by `Idempotency-Key`, or by a hash of the body
- Fan-out from one source to many destinations
- Retries with exponential backoff and jitter, up to 6 attempts by default
- A dead-letter inbox with replay
- A hold for an inactive destination, which does not use an attempt
- A React dashboard for the event feed, the delivery attempts, the inbox and the configuration

## Flow

```mermaid
flowchart LR
    S[Source] -->|POST /ingest| I[Ingest]
    I -->|202| S
    I -->|event and deliveries| L[(Postgres ledger)]
    I -.->|hint| Q[[Redis queue]]
    SW[Sweeper] -->|reads due rows| L
    SW -.->|hint| Q
    Q -.-> W[Worker]
    W -->|claim, then result| L
    W -->|POST| D[Destination]
    R[Replay] -->|dead_letter to pending| L
    R -.->|hint| Q
```

1. A source sends `POST /ingest/{source_name}` with a JSON body and a signature of that body.
2. Ingest verifies the signature with the signing secret of the source.
3. Ingest stores the event and one delivery row for each route of the source, in one transaction. If the source already sent this event, ingest returns `200` with the id of the first event and does not store a row.
4. Ingest puts one job for each delivery on the Redis queue and returns `202`.
5. A worker takes a job, claims its delivery row and sends the payload to the destination as JSON. It then records the attempt with its result.
6. If the attempt fails, the delivery waits for its next attempt. After `max_attempts` failed attempts, 6 by default, the status of the delivery is `dead_letter`.
7. Every 5 seconds, a sweeper in the worker process reads the ledger and queues each delivery that is due. It also queues each delivery that a worker claimed and did not finish before its lease ended. One pass of the sweeper queues at most 100 deliveries.

## Guarantees

- **Postgres is the ledger.** Postgres holds the state of each delivery and the time of its next attempt in the delivery row. A job on the Redis queue is only a hint that tells a worker to look at a row. If Redis loses a job, the hub does not lose the delivery, because the sweeper finds the row and queues it again. The sweeper runs in the worker process, so it needs a running worker.
- **The request path does not call a destination.** Ingest verifies, stores and returns `202`, so a slow destination cannot delay the response to a source. Every outbound request runs in the worker.
- **Delivery is at-least-once.** A worker claims a delivery row atomically before it sends, so two workers do not send the same delivery at the same time. The claim holds a lease of 60 seconds and a token. If the worker stops, the lease ends, and another worker can claim the delivery. If the first worker was only slow, its token no longer matches, so it does not write a result. A destination can therefore receive the same event twice. It must accept a duplicate.
- **Retries end.** An attempt fails in three cases: the destination returns a status outside `2xx`, the worker cannot complete the request, or the response is not complete at the deadline. The deadline is 8 seconds by default. After a failed attempt, the delivery waits for a random time between 0 and a limit. The sweeper starts the next attempt, so the real wait can be up to 5 seconds longer. The limit is 2 seconds after the first failure. It doubles after each failure, so it is 32 seconds after the fifth. After the sixth failed attempt, the delivery goes to the dead-letter inbox.
- **Replay gives one attempt.** The operator can replay only a delivery in the dead-letter inbox. A replay sends the delivery once more. If that attempt also fails, the delivery returns to the inbox immediately, without a new series of retries.
- **An inactive destination does not use attempts.** While a destination is inactive, the worker does not send to it. The worker holds each of its deliveries and looks again after 15 minutes. A hold does not count as an attempt. A hold does not end early when the destination becomes active again.
- **Ingest fixes the routes of an event.** Ingest creates the deliveries of an event from the routes that exist at that moment. A route that the operator adds later does not deliver a stored event. If the operator deletes a route later, the deliveries of a stored event stay, because a delivery row does not refer to a route.
- **A failed signature check always returns the same `401`.** A missing signature and a wrong signature get the same response, so the response does not show which check failed. Ingest compares in constant time, before any write. A request for an unknown source returns `404` before the signature check.

## Limits

- **The API does not have authentication.** A caller that reaches port 8000 can use every endpoint. `GET /events/{event_id}` also returns the request headers of the source, with its signature. Do not publish port 8000 on a public network.
- **Ingest accepts one signature scheme.** The source must send the header `X-Webhook-Signature`. Its value is the HMAC-SHA256 of the raw body as a lower-case hex digest, without a prefix. The body must be a JSON object.
- **A destination gets only the stored JSON.** The outbound request does not hold the original bytes, the headers of the source, a signature or an event id. The worker does not follow a redirect.
- **The retry window is short.** With the defaults, the five backoff limits add up to 62 seconds, and the sweeper can add 5 seconds to each wait. Each attempt can also take up to 8 seconds, because that is the deadline. The sixth attempt therefore ends at most about 2 minutes and 15 seconds after the first attempt starts. An outage of 30 seconds can already fail all six attempts, because each wait is random. The deliveries then wait in the dead-letter inbox for a replay. The settings are environment variables that `backend/app/config.py` lists, but `compose.yml` does not give them to the containers.

## Quick start

The stack needs Docker and [uv](https://docs.astral.sh/uv/). `frontend/mise.toml` pins Node 26 for the dashboard, and CI reads that file.

Compose publishes the ports 5432, 6379 and 8000 on every network interface of the host, so each one must be free. Run the quick start only on a machine that a firewall protects, because Postgres uses the password of `.env.example` and Redis does not have one.

```bash
cp .env.example .env                  # the defaults work for a local stack
docker compose up --build -d          # Postgres, Redis, the API on :8000 and the worker

cd backend
uv sync
set -a; source ../.env; set +a
uv run alembic upgrade head           # a new database volume does not hold the schema
```

Start the dashboard in a second terminal:

```bash
cd frontend
npm ci
npm run dev                           # http://localhost:5173, with /api as a proxy to :8000
```

### One event from end to end

Create a source, a destination and a route that connects them. Each response holds an `id`. The third request needs the ids of the source and the destination. Replace the destination URL with the URL of your receiver. The worker container must reach that URL, and inside the container `localhost` is the container itself. With Docker Desktop, a receiver on the host has the URL `http://host.docker.internal:<port>`.

```bash
curl -s localhost:8000/sources -H 'Content-Type: application/json' \
  -d '{"name": "demo", "signing_secret": "s3cret"}'
curl -s localhost:8000/destinations -H 'Content-Type: application/json' \
  -d '{"name": "receiver", "url": "<the URL of your receiver>"}'
curl -s localhost:8000/routes -H 'Content-Type: application/json' \
  -d '{"source_id": "<the source id>", "destination_id": "<the destination id>"}'
```

Sign a body with the secret of the source, and send it:

```bash
body='{"type": "order.paid", "order": 1}'
sig=$(printf '%s' "$body" | openssl dgst -sha256 -hmac s3cret -hex | sed 's/^.* //')
curl -s localhost:8000/ingest/demo -d "$body" \
  -H "X-Webhook-Signature: $sig" -H 'Idempotency-Key: order-1'
```

The response holds the `event_id`. Add `-i` to a `curl` command to see the status line. `GET /events/{event_id}` then shows each delivery of the event and its attempts. If you send the same request again, ingest returns `200` with the same `event_id`, because the `Idempotency-Key` is the same.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/sources` | Create a source with its signing secret |
| `GET` | `/sources` | List the sources |
| `POST` | `/destinations` | Create a destination |
| `GET` | `/destinations` | List the destinations |
| `PATCH` | `/destinations/{destination_id}` | Set a destination to active or inactive |
| `POST` | `/routes` | Connect a source to a destination |
| `GET` | `/routes` | List the routes |
| `DELETE` | `/routes/{route_id}` | Delete a route |
| `POST` | `/ingest/{source_name}` | Receive a webhook |
| `GET` | `/events` | Read the event feed, with `limit`, `cursor`, a source name and a delivery `status` |
| `GET` | `/events/{event_id}` | Read one event with its deliveries and attempts |
| `GET` | `/deliveries/dead_letter` | Read the dead-letter inbox, with `limit` |
| `POST` | `/deliveries/{delivery_id}/replay` | Replay a dead-lettered delivery |
| `GET` | `/healthz` | Read the health of the API |

The interactive documentation is at `http://localhost:8000/docs`.

## Data model

```mermaid
erDiagram
    sources ||--o{ routes : has
    destinations ||--o{ routes : has
    sources ||--o{ events : receives
    events ||--o{ deliveries : "fans out to"
    destinations ||--o{ deliveries : gets
    deliveries ||--o{ delivery_attempts : records
```

A delivery has one of five statuses: `pending`, `delivering`, `succeeded`, `failed` and `dead_letter`. A `failed` delivery is not final, because it waits for its next attempt. The worker does not send a `succeeded` or a `dead_letter` delivery again. Only a replay by the operator moves a `dead_letter` delivery back to `pending`.

## Stack

| Part | Tools |
| --- | --- |
| API | Python 3.15, FastAPI, Pydantic 2 |
| Data | PostgreSQL 18, SQLAlchemy 2.1 with asyncpg, Alembic |
| Worker | SAQ on Redis 8, httpx |
| Dashboard | React 19, TypeScript 7, Vite 8, TanStack Query and Router, Tailwind 4 |
| Tests | pytest with pytest-asyncio and respx, Vitest with MSW |
| Checks | ruff, basedpyright, oxlint, Prettier, prek, GitHub Actions |

## Checks

The backend tests need a second database:

```bash
docker compose exec db createdb -U webhook webhook_hub_test
```

Run the backend checks in `backend/`, with the variables of `.env` in the shell:

```bash
uv run pytest
uv run ruff check && uv run ruff format --check
uv run basedpyright
```

Run the frontend checks in `frontend/`:

```bash
npm test
npm run lint
npm run typecheck
npm run format:check
```

CI runs these checks on each pull request. It also checks the workflow files, the commit subjects and the migrations.

## Roadmap

- A public deployment
- Transformation rules for a payload, for each route
- Signed outbound requests

The schema already holds three columns that the code does not read yet: `routes.transform`, `routes.event_type_filter` and `destinations.signing_secret`.

## License

MIT. See [LICENSE.md](LICENSE.md).
