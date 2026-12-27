# Tomato Live architecture

## Request and event flow

```mermaid
flowchart TD
    C[Customer] -->|Orders and tracking| A[FastAPI + auth]
    R[Restaurant] -->|Food status| A
    D[Rider] -->|Pings and offers| A
    P[Payments] -->|Signed webhook| A
    O[Admin] -->|Delays| A
    A -->|Order and rider data| DB[(PostgreSQL + PostGIS)]
    A -->|Queue on READY| Q[dispatch_jobs table]
    Q -->|Lock due job| W[Async dispatch worker]
    W -->|Reserve nearest rider| DB
    W -->|Retry or retire job| Q
    A -->|Subscribe| T[SSE tracking]
    DB -->|Notify and refresh| T
    T -->|Status, GPS and ETA| C
    A -->|Question or delay| S[Support tools]
    S -->|Question + tools| G[Groq]
    G -->|Tool selection| S
    DB -->|Order facts| S
    S -->|Answer or report| A
```

The queue is a PostgreSQL table. The worker runs separately from HTTP requests. Riders poll for offers, then confirm pickup and delivery through the API. Tracking and support run inside the API process.

The local API and worker run as separate processes. The [Render entry point](deploy/render.py) starts both in one container after dbmate finishes migrations. A sleeping free service pauses both tasks. Committed dispatch jobs remain in Postgres.

## Data model

```mermaid
erDiagram
    actors ||--o{ orders : places
    actors ||--o{ orders : prepares
    actors ||--o| rider_locations : reports
    actors ||--o{ offers : receives
    actors ||--o{ assignments : carries
    orders ||--|{ order_status_history : records
    orders o|--o| order_creation_keys : replays
    orders ||--o| payments : receives
    orders ||--o| dispatch_jobs : queues
    orders ||--o{ offers : attempts
    orders ||--o| assignments : assigns
```

| Records | Invariant |
| --- | --- |
| Actors and orders | A verified customer places an order at one restaurant. Pickup and drop-off are stored on the order. Totals are integer minor units. |
| Creation keys and status history | A unique customer and key pair stores a validated payload hash and original response. Each committed transition records the actor and timestamp. |
| Payments | Unique provider event and order IDs prevent duplicate payment. The restaurant can accept only after a matching payment. |
| Jobs and offers | One job per READY order. A partial unique index allows only one pending offer per order. Expired attempts remain as history. |
| Assignments | The order ID is the primary key. Delivery or cancellation marks the slot released. |
| Rider locations | One timestamped row per rider. A GiST index supports searches around pickup. |

## Walkthrough and trade-offs

### What prevents double assignment or overload?

READY and the queue insert commit together. Workers lock due jobs and orders with `FOR UPDATE SKIP LOCKED`. Before reserving, the worker locks the candidate rider and rechecks capacity in a fresh SQL statement. Active assignments and unexpired offers each count as one slot. Acceptance changes the offer, creates the assignment and deletes the job in one transaction. Database constraints backstop the locks. [Queue](src/backend/dispatch/worker.py) · [Reservations](src/backend/dispatch/offers.py) · [Race tests](tests/dispatch/test_races.py)

### What happens if a rider accepts late?

After taking locks the API checks the database clock. At or after the 30-second deadline it returns HTTP 409, even when the worker is offline. The worker expires the offer and skips that rider for the next search. With no candidate it retries after two seconds. Under `make recovery-test` a replacement worker finishes the handoff.

### How do location writes scale?

At one ping per rider every five seconds, 100 riders average 20 writes per second. A conditional upsert prevents older writes from overwriting newer positions. The online view excludes positions aged 60 seconds or more. PostGIS filters by radius before ranking by distance. This keeps capacity and geography in one database, at the cost of updating the spatial index on movement.

### What does a customer see after reconnecting?

PostgreSQL notifications wake the API after commit. SSE sends an ownership-filtered snapshot on connection and a full update on change. Reconnecting fetches current state without replaying every movement. ETA uses straight-line travel at 5 m/s and omits road and traffic effects. Stale coordinates and ETA become null.

### What if AI support fails?

Groq selects `get_order_status` or `get_delay_reason`. The server checks ownership, reads current facts and formats the answer. The model cannot choose another order or supply customer-facing status text. A local read-only tool handles unavailable or malformed provider responses. Without a promised arrival time the system describes observed waits and leaves unsupported causes unknown.

### How does rate limiting affect dispatch?

The API counts requests in fixed one-minute windows in memory. Each verified JWT subject gets an independent quota, so one simulator can drive many riders from one address. Public endpoints use the client address reported by the server, which can be shared behind a proxy. Counters reset on restart. Multiple API processes would need a shared counter for a global limit.

## Operational limits

The [scheduled check](.github/workflows/health.yml) requests `GET /health` every ten minutes. It verifies API and database connectivity only. GitHub may delay scheduled runs. The free Render instance can still sleep or restart. The [local simulator](load/driver.py) compresses delivery time to four seconds and exercises dispatch through HTTP. Its timings are local measurements.
