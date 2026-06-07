<p align="center">
  <img src="docs/logo.svg" alt="Argus" width="320"/>
</p>

<h3 align="center">Argus — Idempotency Proxy</h3>

<p align="center">
  A Stripe-style idempotency reverse proxy.<br/>
  Guarantees at-most-once upstream execution for retried HTTP requests — zero upstream changes required.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11+-blue?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white"/>
  <img src="https://img.shields.io/badge/SQLite-embedded-003B57?style=flat-square&logo=sqlite&logoColor=white"/>
  <img src="https://img.shields.io/badge/tests-20%20passed-brightgreen?style=flat-square"/>
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square"/>
  <img src="https://img.shields.io/github/actions/workflow/status/AbhayArya1/argus/ci.yml?style=flat-square&label=CI"/>
</p>

---

## Why Argus?

Argus Panoptes — the Greek giant with 100 eyes who never slept, never blinked, never missed anything. He was assigned to guard, and nothing got past him twice.

That is exactly what this proxy does — **it sees every request, remembers every key, and nothing gets past it twice.**

---

## Why I Built This

At TCS, I built a monitoring tool where users clicking "Report Issue" multiple times created duplicate support tickets. That bug was the seed of this project. I wanted to understand how Stripe and Razorpay solve the same problem at scale — and then build it myself.

---

## The Problem

When a client retries a `POST /payment` due to a network timeout, the upstream has no way to know if the original request succeeded. Without idempotency, retries cause:

- Duplicate charges
- Duplicate orders
- Duplicate notifications

**Argus sits in front of your service and deduplicates at the network layer.**
No code changes to your upstream required.

```
Client ──► Argus :8000 ──► Your Service :9999
               │
           SQLite DB
       (idempotency records)
```

---

## The Four Scenarios

| Request | Argus Behaviour | Response |
|---|---|---|
| ✅ New key | Forwards to upstream, caches response | Upstream's live response |
| ♻️ Same key, same body | Returns cached response — upstream **not called** | Cached + `x-idempotent-replay: true` |
| ❌ Same key, different body | Rejects — fingerprint mismatch | `422 Unprocessable Entity` |
| ⏳ Same key, in-flight | Rejects — concurrent duplicate | `409 Conflict` |

---

## Quick Start

```bash
git clone https://github.com/AbhayArya1/argus.git
cd argus

python -m venv .venv
source .venv/Scripts/activate    # Windows Git Bash
# source .venv/bin/activate      # Mac / Linux

pip install -r requirements.txt
```

Then open **3 terminals**:

```bash
# Terminal 1 — mock upstream
python demo/terminal1_upstream.py

# Terminal 2 — Argus proxy
python demo/terminal2_idempotency_layer.py

# Terminal 3 — client
python demo/terminal3_client.py 1    # first request
python demo/terminal3_client.py 2    # duplicate → replay
python demo/terminal3_client.py 3    # tampered body → 422
python demo/terminal3_client.py 4    # 500 + retry
python demo/terminal3_client.py 5    # wrong API key → 401
python demo/terminal3_client.py 6    # DB state
```

Full setup guide → [`SETUP.md`](SETUP.md)

---

## In Action

### Service Startup
![startup](docs/screenshots/startup.png)

### Swagger UI
![swagger](docs/screenshots/swagger-ui.png)

### First Request — Upstream Hit
![first request](docs/screenshots/first-request.png)

### Duplicate Request — Cached Replay
![replay](docs/screenshots/replay.png)

### Same Key, Different Body — 422
![422](docs/screenshots/422.png)

### Upstream 500 — Not Cached, Retry Succeeds
![500 retry](docs/screenshots/500-retry.png)

### Wrong API Key — 401
![401](docs/screenshots/401.png)

### Database State
![db state](docs/screenshots/db-state.png)

### 20 Tests Passing
![tests](docs/screenshots/tests-passing.png)

---

## How It Works

### Two-Phase Locking

```
Phase 1: acquire lock(key) → check/insert record → set in_flight → release lock
Phase 2: forward to upstream  ← lock NOT held during network I/O
Phase 3: acquire lock(key) → update state → completed | failed → release lock
```

Releasing the lock during the upstream call means concurrent retries see `in_flight`
immediately and get a fast 409 — instead of queuing behind the upstream call for seconds.

### State Machine

```
(none) ──► in_flight ──► completed   ← cached, replayed on retry
                │
                └──► failed          ← 5xx, key stays retryable
```

### Fingerprinting

SHA-256 hash of `METHOD + path + body`. Same key with a different body → fingerprints
won't match → rejected with 422. Prevents accidental double-charge with a modified amount.

### Sequence Diagram — New Key

```
Client        Argus              SQLite         Upstream
  │               │                 │                │
  ├── POST ───────►│                 │                │
  │                │── get(key) ─────►│                │
  │                │◄── None ────────│                │
  │                │── insert in_flight►│               │
  │                │─────────────────────── forward ───►│
  │                │◄────────────────────── 200 ────────│
  │                │── update completed►│               │
  │◄── 200 ────────│                 │                │
```

### Sequence Diagram — Cached Replay

```
Client        Argus              SQLite         Upstream
  │               │                 │                │
  ├── POST ───────►│                 │                │
  │                │── get(key) ─────►│                │
  │                │◄── completed ───│                │
  │◄── cached ─────│                 │           (not called)
```

---

## Project Structure

```
argus/
├── src/
│   ├── main.py          # FastAPI app, lifespan, proxy handler
│   ├── models.py        # SQLModel — IdempotencyRecord
│   ├── db.py            # Engine + session factory
│   ├── fingerprint.py   # SHA-256 fingerprint
│   ├── locks.py         # Per-key asyncio.Lock registry
│   ├── eviction.py      # Background eviction + crash recovery
│   └── config.py        # Settings from env vars
├── demo/
│   ├── terminal1_upstream.py          # Mock upstream server
│   ├── terminal2_idempotency_layer.py # Argus proxy server
│   └── terminal3_client.py           # Client — all 6 scenarios
├── tests/
│   ├── conftest.py      # In-memory SQLite fixtures
│   └── test_proxy.py    # 20 tests, all 6 invariants
├── docs/
│   ├── logo.svg
│   ├── DESIGN.md        # Architecture, invariants, state machine
│   ├── DECISIONS.md     # Every design decision with rationale
│   └── screenshots/
├── .github/
│   └── workflows/
│       └── ci.yml       # GitHub Actions — runs tests on every push
├── .env.example
├── requirements.txt
├── pytest.ini
└── SETUP.md
```

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `UPSTREAM_URL` | `http://localhost:9999` | Target service to proxy to |
| `API_KEY` | `dev-secret` | Shared secret for `X-API-Key` header |
| `RECORD_TTL_SECONDS` | `86400` | Key lifetime (24 hours) |
| `IN_FLIGHT_TIMEOUT_SECONDS` | `60` | Crash recovery threshold |
| `EVICTION_INTERVAL_SECONDS` | `60` | Background sweep interval |
| `DB_PATH` | `data/idempotency.db` | SQLite file path |

---

## Tests

```bash
pytest tests/ -v
```

20 tests covering all 6 invariants:

1. At-most-once upstream execution
2. Fingerprint as equality predicate
3. In-flight returns 409
4. Crash recovery — stuck `in_flight` → `failed`
5. 5xx never cached
6. Storage bounded by eviction

---

## Tech Stack

| | Technology | Why |
|---|---|---|
| **Framework** | FastAPI | Native async, automatic OpenAPI, dependency injection |
| **Database** | SQLite + SQLModel | Zero ops, ACID, sufficient for single-node |
| **Locking** | asyncio.Lock per key | No DB overhead, non-blocking concurrent retries |
| **Fingerprint** | SHA-256 (hashlib) | Collision-resistant, stdlib, zero dependencies |
| **HTTP client** | httpx AsyncClient | Async-native, mirrors requests API |

---

## Explicit Non-Goals

Argus intentionally excludes the following. Each decision is documented in `docs/DECISIONS.md`:

- ❌ Redis or any distributed cache
- ❌ Multi-node horizontal scaling
- ❌ Per-tenant API key scoping
- ❌ Prometheus metrics or distributed tracing
- ❌ Admin UI or dashboard
- ❌ Kubernetes manifests or Docker Compose
- ❌ Query string included in fingerprint

Argus solves one problem on a single node, and solves it well.

---

## Documentation

| Document | Contents |
|---|---|
| [`SETUP.md`](SETUP.md) | Complete setup, run, test, and troubleshooting guide |
| [`docs/DESIGN.md`](docs/DESIGN.md) | Architecture, invariants, DB schema, state machine |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Every design decision with tradeoffs and rationale |

---

Built by **[Abhaydeep Arya](https://linkedin.com/in/abhaydeep-arya-61b42114b)** · [LinkedIn](https://linkedin.com/in/abhaydeep-arya-61b42114b)
