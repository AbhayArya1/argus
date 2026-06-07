# SETUP.md — Complete Setup & Run Guide

Everything from zero to a running Argus instance with passing tests.
No steps are skipped. Follow in order.

---

## Prerequisites

```bash
python --version     # Must be 3.10 or higher
git --version        # Any version
```

---

## Part 1 — Project Setup

### Step 1: Clone the repository

```bash
git clone https://github.com/AbhayArya1/argus.git
cd argus
```

### Step 2: Create a virtual environment

```bash
python -m venv .venv
```

This creates a self-contained Python environment inside the project folder.
It does **not** affect your system Python.

### Step 3: Activate the virtual environment

**Git Bash (Windows):**
```bash
source .venv/Scripts/activate
```

**Mac / Linux:**
```bash
source .venv/bin/activate
```

Your terminal prompt changes to show `(venv)`. Do this every time you open
a new terminal for this project.

### Step 4: Install dependencies

```bash
pip install -r requirements.txt
```

Expected output ends with:
```
Successfully installed fastapi-0.x httpx-0.x sqlmodel-0.x uvicorn-0.x ...
```

If you see `error: externally-managed-environment`, the venv is not active.
Re-run the activate command and try again.

### Step 5: Verify pytest config

```bash
cat pytest.ini
```

Should contain:
```
[pytest]
asyncio_mode = auto
testpaths = tests
```

---

## Part 2 — Running Argus

Argus is a proxy — it needs something to proxy to.
Use **3 terminals**, all with the venv active.

### Terminal 1 — Mock Upstream Server

```bash
source .venv/Scripts/activate        # Git Bash
python demo/terminal1_upstream.py
```

**Expected output:**
```
══════════════════════════════════════════════════════
  TERMINAL 1 — Mock Upstream Server
══════════════════════════════════════════════════════

  Listening on  : http://localhost:9999
  Role          : The real business service (payment processor)
  Watch this    : Every upstream hit prints here

  Waiting for requests...
```

Leave this running. Every upstream hit will print here in green.

### Terminal 2 — Argus Idempotency Layer

```bash
source .venv/Scripts/activate        # Git Bash
python demo/terminal2_idempotency_layer.py
```

**Expected output:**
```
══════════════════════════════════════════════════════
  TERMINAL 2 — Argus Idempotency Layer
══════════════════════════════════════════════════════

  Listening on  : http://localhost:8000
  Upstream      : http://localhost:9999
  API Key       : dev-secret
  Swagger UI    : http://localhost:8000/docs

  Role          : Idempotency proxy — deduplicates retried requests
  Watch this    : Key lookups, state transitions, cache hits
```

Leave this running. You will see state transitions logged here — `in_flight → completed`.

### Terminal 3 — Client

```bash
source .venv/Scripts/activate        # Git Bash
python demo/terminal3_client.py      # shows the menu
```

---

## Part 3 — Demo Scenarios

Run each scenario from Terminal 3 in order.

### Scenario 1 — First Request

```bash
python demo/terminal3_client.py 1
```

New UUID key generated and saved. Request forwarded to upstream.
Watch Terminal 1 — `[HIT #1]` appears.

### Scenario 2 — Duplicate Request (Replay)

```bash
python demo/terminal3_client.py 2
```

Same key reused. Response returned from cache.
Watch Terminal 1 — **no new hit appears**.
Response includes `x-idempotent-replay: true`.

### Scenario 3 — Same Key, Different Body → 422

```bash
python demo/terminal3_client.py 3
```

Same key, tampered amount. Fingerprint mismatch detected.
Returns `422 Unprocessable Entity`. Upstream never called.

### Scenario 4 — Upstream 500 + Retry

```bash
python demo/terminal3_client.py 4
```

First request forces upstream to return 500. Record saved as `failed`.
Second request (same key) retries — upstream called again, returns 200.
Watch Terminal 1 — two hits appear for this key.

### Scenario 5 — Wrong API Key → 401

```bash
python demo/terminal3_client.py 5
```

Request sent with wrong API key. Rejected immediately.
Upstream never called, no DB record created.

### Scenario 6 — Database State

```bash
python demo/terminal3_client.py 6
```

Reads SQLite directly and prints all idempotency records —
key, state, fingerprint, HTTP status, timestamps.

---

## Part 4 — Running the Test Suite

The test suite uses in-memory SQLite and mocks all upstream calls.
You do **not** need the servers running.

```bash
pytest tests/ -v
```

**Expected output:**
```
tests/test_proxy.py::test_health PASSED
tests/test_proxy.py::test_missing_api_key_returns_422 PASSED
tests/test_proxy.py::test_wrong_api_key_returns_401 PASSED
tests/test_proxy.py::test_missing_idempotency_key_returns_422 PASSED
tests/test_proxy.py::test_cache_hit_upstream_called_once PASSED
tests/test_proxy.py::test_replay_body_matches_original PASSED
tests/test_proxy.py::test_different_keys_both_reach_upstream PASSED
tests/test_proxy.py::test_same_key_different_body_returns_422 PASSED
tests/test_proxy.py::test_in_flight_record_returns_409 PASSED
tests/test_proxy.py::test_recover_in_flight_older_than_timeout PASSED
tests/test_proxy.py::test_recent_in_flight_not_recovered PASSED
tests/test_proxy.py::test_5xx_not_cached_allows_retry PASSED
tests/test_proxy.py::test_4xx_is_cached_not_retried PASSED
tests/test_proxy.py::test_eviction_deletes_expired_records PASSED
tests/test_proxy.py::test_eviction_keeps_live_records PASSED
tests/test_proxy.py::test_failed_record_is_retryable PASSED
tests/test_proxy.py::test_fingerprint_deterministic PASSED
tests/test_proxy.py::test_fingerprint_body_sensitive PASSED
tests/test_proxy.py::test_fingerprint_method_sensitive PASSED
tests/test_proxy.py::test_fingerprint_is_64_char_hex PASSED

20 passed in 0.98s
```

---

## Part 5 — Inspecting the Database

After running scenarios, inspect the SQLite DB directly:

```bash
python demo/terminal3_client.py 6
```

Or use **DB Browser for SQLite** (free GUI):
- Download from [sqlitebrowser.org](https://sqlitebrowser.org)
- Open `data/idempotency.db`
- Browse `idempotencyrecord` table

Columns: `key`, `state`, `fingerprint`, `upstream_method`, `upstream_path`,
`response_status`, `response_body`, `response_headers`, `created_at`,
`updated_at`, `expires_at`.

---

## Configuration

All settings via environment variables. Copy `.env.example` to `.env` and edit:

```bash
cp .env.example .env
```

| Variable | Default | Description |
|---|---|---|
| `UPSTREAM_URL` | `http://localhost:9999` | Target service to proxy to |
| `API_KEY` | `dev-secret` | Shared secret for X-API-Key header |
| `RECORD_TTL_SECONDS` | `86400` | Key lifetime in seconds (24 hours) |
| `IN_FLIGHT_TIMEOUT_SECONDS` | `60` | Crash recovery threshold |
| `EVICTION_INTERVAL_SECONDS` | `60` | Background sweep interval |
| `DB_PATH` | `data/idempotency.db` | SQLite file path |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `ModuleNotFoundError: No module named 'src'` | Run from project root, not from inside `demo/` |
| `error: externally-managed-environment` | Venv not active — run `source .venv/Scripts/activate` |
| Port already in use | Kill the process: `kill $(lsof -t -i:8000)` |
| `uvicorn: command not found` | Venv not active |
| DB not found in scenario 6 | Run scenarios 1-5 first to create records |
| `demo/.last_key` not found | Run scenario 1 first |

---

## Daily Workflow

```bash
# Terminal 1 — mock upstream
cd argus && source .venv/Scripts/activate
python demo/terminal1_upstream.py

# Terminal 2 — Argus proxy
cd argus && source .venv/Scripts/activate
python demo/terminal2_idempotency_layer.py

# Terminal 3 — client / tests
cd argus && source .venv/Scripts/activate
python demo/terminal3_client.py 1
pytest tests/ -v
```

---

## Documentation

| Document | Contents |
|---|---|
| [`docs/DESIGN.md`](docs/DESIGN.md) | Architecture, invariants, DB schema, state machine, sequence diagrams |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Every design decision with tradeoffs and rationale |
| [`SETUP.md`](SETUP.md) | This file — setup, run, test, troubleshoot |
