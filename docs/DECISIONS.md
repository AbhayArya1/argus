# Design Decisions Log
Every non-trivial design choice made during the v1 build.

---

## 2026-05-09 — SQLite over Postgres for v1
**Context:** Need durable storage for idempotency records. Single-node v1 deployment.

**Options considered:**
1. (a) SQLite — single file, embedded, no ops.
2. (b) Postgres — networked, requires container or managed service.

**Chosen:** SQLite

**Why:** Zero ops overhead for v1. Sufficient performance for hundreds of QPS on a single node. Migrating to Postgres is a clear, documented path if needed.

**Tradeoff:** Cannot scale writes across multiple processes/nodes — out of scope for v1.

**Reversibility:** Medium — schema is portable; would need to swap SQLAlchemy/SQLModel driver and add connection pooling.

---

## 2026-05-09 — Fingerprint canonicalization: method + path + body
**Context:** Need to detect when the same Idempotency-Key arrives with a different request body — client misuse, must reject with 422.

**Options considered:**
1. (a) Hash full request including headers
2. (b) Hash method + path + body only
3. (c) Hash a hash-of-business-fields the client explicitly declares

**Chosen:** Method + path + body, SHA-256.

**Why:** Headers are client-injected (User-Agent, X-Forwarded-For) and would cause false mismatches. Body is the semantically meaningful payload.

**Tradeoff:** Two requests with the same key and body but different query strings will have the same fingerprint. Acceptable for v1; query-string inclusion is V2.

**Reversibility:** Cheap — fingerprint is computed at request time, not stored. Old keys with old format expire via TTL.

---

## 2026-05-09 — Two-phase locking (release lock before upstream call)
**Context:** Holding the lock across the full upstream call would block all concurrent retries for the entire upstream duration (potentially seconds).

**Options considered:**
1. (a) Hold lock through full upstream call — simple but blocking
2. (b) Two-phase: insert in_flight → release → upstream → re-acquire → update

**Chosen:** Two-phase locking.

**Why:** Concurrent retries see the `in_flight` row immediately and return 409 without waiting. Gives clients fast feedback instead of a queue.

**Tradeoff:** A small window exists where the lock is not held and the record is in_flight. A concurrent request for the same key during that window returns 409 correctly.

**Reversibility:** Cheap — the locking strategy is contained in `src/main.py` proxy handler.

---

## 2026-05-09 — 4xx responses are cached; 5xx are not
**Context:** Need a policy for which upstream responses are "permanent enough" to cache.

**Options considered:**
1. (a) Cache all non-5xx (2xx + 4xx)
2. (b) Cache only 2xx
3. (c) Let client configure per-request

**Chosen:** Cache 2xx and 4xx. Never cache 5xx.

**Why:** 4xx is a client error — the request was malformed. Caching it stops the retry loop and signals the key is consumed. 5xx is a server error — the upstream was unavailable. Caching 5xx would lock the client out of the key permanently. Option (c) is V2 complexity.

**Tradeoff:** A 400 caused by a transient bug (e.g. a schema change) will be cached for 24h with that key. Client must use a new key if they want to retry.

**Reversibility:** Cheap — the state transition logic is a single conditional in the proxy handler.

---

## 2026-05-09 — asyncio.Lock per key (not DB-level locking)
**Context:** Need to prevent two concurrent requests with the same key from both proceeding to the upstream.

**Options considered:**
1. (a) asyncio.Lock per key in memory
2. (b) SQLite row-level locking (SELECT FOR UPDATE — not supported in SQLite)
3. (c) Redis distributed lock (Redlock)

**Chosen:** asyncio.Lock per key in memory.

**Why:** Single uvicorn worker. Memory locks are sufficient and have no external dependencies. Redis is the obvious V2 escalation path if multi-process is ever needed.

**Tradeoff:** Locks do not survive process restarts. Crash recovery is handled by the `in_flight_timeout_seconds` mechanism instead. Not suitable for multi-worker deployment.

**Reversibility:** Medium — replacing with Redis Redlock requires adding a Redis dependency and changing the lock acquisition site in `src/main.py`.

---

## 2026-05-09 — Single shared API key authentication
**Context:** Need some form of auth to prevent open-proxy abuse.

**Options considered:**
1. (a) Single shared secret via X-API-Key header
2. (b) Per-tenant JWT authentication
3. (c) No auth (internal-only deployment)

**Chosen:** Single shared secret.

**Why:** Simplest viable auth for v1 single-tenant deployment. JWT rotation, per-tenant keys, and OAuth are V2. The secret is injected via environment variable, not hardcoded.

**Tradeoff:** Key rotation requires restart. No per-tenant audit trail.

**Reversibility:** Cheap — auth is a single FastAPI dependency (`verify_api_key`). Swapping in JWT validation is a drop-in replacement.

---

## 2026-05-09 — 60-second in_flight timeout for crash recovery
**Context:** If the process crashes while a record is `in_flight`, it will never transition to `completed` or `failed`. Need a recovery strategy.

**Options considered:**
1. (a) On startup, transition all in_flight → failed
2. (b) Mark in_flight with a timestamp; recover only those older than a timeout
3. (c) Persist per-request timeout deadline at insert time

**Chosen:** Option (b) — recover only in_flight records older than `IN_FLIGHT_TIMEOUT_SECONDS` (default: 60s).

**Why:** Option (a) would incorrectly recover genuinely in-flight records during a graceful restart. 60 seconds is larger than any reasonable upstream timeout, so a record older than that is definitionally stuck.

**Tradeoff:** Records that were genuinely in-flight during a crash within the 60s window remain in_flight until the next eviction sweep. Clients see 409 during this window (max 60s) and then can retry once the record transitions to failed.

**Reversibility:** Cheap — the timeout value is an env var.
