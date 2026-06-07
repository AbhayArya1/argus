# Design Document — Idempotency Service v1

> **How to use this template.** Read each section. Replace the prose in your own
> words. Do not skip the [FILL IN] markers — those are decisions only you can
> make. Target time to fill: 60 minutes. Target length when complete: 4-6 pages
> of GitHub-rendered Markdown.
>
> **Why your own words matter.** The first task of Sprint 1 is to re-read this
> document. The first sentence of every interview defense traces back to a
> claim made here. If the words aren't yours, you can't defend them.

---

## 1. Problem Statement

When an HTTP client retries a request — because of a network blip, a timeout,
or a slow response — most server-side systems treat each retry as a brand-new
request. This causes duplicate side effects: double charges on payment APIs,
duplicate webhook processing, double order placement, double email sends.

The idempotency pattern solves this by attaching a unique `Idempotency-Key`
header to each retryable request. The server records the key on first sight
and serves a cached response for any subsequent retry with the same key,
guaranteeing **at-most-once execution** of the underlying operation.

Stripe popularized the pattern at scale. Razorpay, AWS, GitHub webhooks, and
most modern fintech APIs use variants of it. Implementing it correctly is
non-trivial — race conditions under concurrent retries, semantic equivalence
of "the same request," and crash recovery mid-execution are the three hard
problems.

**Why this project exists for me specifically.** At TCS , We have built a monitoring tool and added a report button  by which user can report any issue . Sometime user would click the button multiple times, resulted in multiple tickets to get created instead of one . We were facing this issue alot. That's when I researched and learned about idempotency . And that concept excited me. 
I then learned how payment systems work using idempotency. So I built a service that demonstrate how indempotency layer works

---

## 2. User Story

A backend service developer wants to make their existing HTTP API idempotent
without modifying the application code. They run this service as a reverse
proxy in front of their existing backend. Clients send requests through the
proxy with an `Idempotency-Key` header. The proxy guarantees that no two
requests with the same key cause duplicate execution against the upstream,
regardless of network retries, concurrent arrivals, or process crashes.

**Concrete example flow:**

1. Client generates a UUID `idem-123` and sends `POST /charge` with body
   `{"amount": 2000, "currency": "INR"}` plus header `Idempotency-Key: idem-123`.
2. Proxy receives the request, fingerprints the body, stores `idem-123` with
   state `in_flight`, forwards to upstream, receives `200 OK`, stores the
   response, returns it to the client.
3. Network blips. Client retries the same request with the same key.
4. Proxy looks up `idem-123`, sees state `completed`, returns the stored
   response with header `X-Idempotent-Replay: true`. Upstream is never
   called a second time.

**Out of user story:** authentication semantics for the upstream itself,
rate limiting, request transformation. The proxy is purely an idempotency
layer.

---

## 3. Architecture

### High-level component diagram

```
       ┌──────────┐
       │  Client  │
       └────┬─────┘
            │ POST /proxy/<path>
            │ Idempotency-Key: idem-123
            │ X-API-Key: <secret>
            ▼
┌───────────────────────────────────────┐
│         Idempotency Service           │
│  ┌─────────────────────────────────┐  │
│  │  API Key Auth Middleware        │  │
│  └────────────────┬────────────────┘  │
│  ┌────────────────▼────────────────┐  │
│  │  Request ID Middleware          │  │
│  └────────────────┬────────────────┘  │
│  ┌────────────────▼────────────────┐  │
│  │  /proxy Handler                 │  │
│  │   1. Acquire per-key Lock       │  │
│  │   2. Compute SHA-256 fingerprint│  │
│  │   3. Look up record in SQLite   │  │
│  │   4. Branch:                    │  │
│  │      - cache hit → return       │  │
│  │      - mismatch → 422           │  │
│  │      - in_flight → 409          │  │
│  │      - miss → forward upstream  │  │
│  │   5. Update record + release    │  │
│  └────────────────┬────────────────┘  │
│  ┌────────────────▼────────────────┐  │
│  │  Eviction Loop (background)     │  │
│  │   - sweeps expired records      │  │
│  │   - runs every 60 seconds       │  │
│  └─────────────────────────────────┘  │
└────────────────┬──────────────────────┘
                 │ httpx.AsyncClient
                 ▼
       ┌──────────────────┐
       │  Upstream API    │
       └──────────────────┘
```

### Data flow — cache miss path (first request)

1. Request enters middleware chain.
2. API key validated; request ID generated.
3. Per-key `asyncio.Lock` acquired.
4. SHA-256 fingerprint computed over `(method, path, body)`.
5. SQLite lookup by key — no record found.
6. Insert new record: `state=in_flight`, `fingerprint=...`, `expires_at=now+24h`.
7. Lock released (so concurrent retries can see `in_flight` immediately).
8. `httpx.AsyncClient` forwards request to upstream, awaits response.
9. Re-acquire lock. Update record: `state=completed`, store status, body, headers.
10. Lock released. Return response to client.

### Data flow — cache hit path (retry)

1. Steps 1-4 identical.
2. SQLite lookup finds record with `state=completed` and matching fingerprint.
3. Deserialize stored response. Add `X-Idempotent-Replay: true` header.
4. Return without forwarding to upstream.

### Why two-phase locking?

Holding the lock during the full upstream call would block all concurrent
retries for the entire upstream duration — multiple seconds for a slow API.
By releasing the lock between the `in_flight` insert and the upstream call,
concurrent retries see the `in_flight` row immediately and return `409`
instead of blocking. This is documented in DECISIONS.md.

---

## 4. Data Model

Single table: `idempotencyrecord`. Schema lives in `src/models.py`.

| Field             | Type      | Notes                                          |
|-------------------|-----------|------------------------------------------------|
| `key`             | str (PK)  | The Idempotency-Key from the client header     |
| `fingerprint`     | str       | SHA-256 hex of (method, path, body)            |
| `state`           | str       | `in_flight` \| `completed` \| `failed`         |
| `upstream_method` | str       | HTTP method forwarded                          |
| `upstream_path`   | str       | Path forwarded to upstream                     |
| `response_status` | int?      | HTTP status from upstream (null while in_flight)|
| `response_body`   | str?      | Upstream response body                         |
| `response_headers`| str?      | JSON-serialized header dict                    |
| `created_at`      | datetime  | First-seen timestamp                           |
| `updated_at`      | datetime  | Last state transition                          |
| `expires_at`      | datetime  | Eviction target. Default: created_at + 24h     |

### State machine

```
   ┌──────────┐  upstream 2xx/4xx   ┌────────────┐
   │ in_flight├────────────────────▶│ completed  │──┐
   └─────┬────┘                     └────────────┘  │
         │                                          │
         │  upstream 5xx,                           │ TTL expires
         │  60s timeout, or                         │ → row deleted
         │  client disconnect                       │
         ▼                                          │
   ┌──────────┐                                     │
   │  failed  │─── retry allowed ──────────────────▶│
   └──────────┘                                     │
                                                    ▼
                                             ┌──────────┐
                                             │ (deleted)│
                                             └──────────┘
```

**Allowed transitions:**
- `(none) → in_flight` — first request seen
- `in_flight → completed` — upstream returned 2xx or 4xx
- `in_flight → failed` — upstream returned 5xx, or 60s timeout reached, or
  startup recovery
- `failed → in_flight` — retry allowed; new request with same key
- `completed → (deleted)` — TTL eviction sweep
- `failed → (deleted)` — TTL eviction sweep

**Disallowed transitions:**
- `completed → in_flight` — once cached, the response is the response. A
  retry serves the cache; it does not re-execute.
- `completed → failed` — a successful execution does not become a failure.

---

## 5. Core Invariants

These are the contracts the system must never violate. Each one maps to a
test in the suite.

**Invariant 1 — At-most-once upstream execution.**
For any sequence of requests with the same `Idempotency-Key` and matching
fingerprint, the upstream is called at most once. Verified by the Locust
load test: 50 concurrent users, counting upstream, zero duplicate
`(key, fingerprint)` pairs.

**Invariant 2 — Fingerprint is the equality predicate.**
Two requests are "the same request" if and only if their SHA-256 fingerprints
match. Same key with mismatched fingerprint returns `422`. Documented in
DECISIONS.md.

**Invariant 3 — In-flight requests do not block subsequent retries.**
A request arriving while another with the same key is `in_flight` returns
`409` immediately. It does not wait. The client decides when to retry,
informed by the `retry_after` value in the response.

**Invariant 4 — Crash recovery is bounded.**
A record stuck in `in_flight` for more than 60 seconds is recoverable. On
startup, all such records transition to `failed` (which is retryable).
The 60-second window is configurable but defaults to a value larger than
any reasonable upstream timeout.

**Invariant 5 — 5xx is never cached.**
Upstream `5xx` responses transition the record to `failed`, not `completed`.
`5xx` is retryable by definition; caching it would lock the client out of
the key. `2xx` and `4xx` are cached.

**Invariant 6 — Storage growth is bounded.**
Every record has an `expires_at`. Background eviction runs every 60 seconds
and deletes expired records. There is no path that creates a record without
an expiration.

---

## 6. Out of Scope (v1)

These were considered and explicitly cut. Pulling any of them into v1 is
scope creep and is not allowed.

| Feature                              | Why deferred                          |
|--------------------------------------|---------------------------------------|
| Redis or any external cache          | `asyncio.Lock` + SQLite is sufficient for v1. Redis is the obvious escalation if multi-process is ever needed. |
| Postgres or any networked DB         | SQLite is the boring correct choice for single-node single-process. |
| Distributed deployment               | Single uvicorn worker. Multi-worker would require DB-level locking. |
| Web UI                               | API only. UI adds frontend tax with zero interview ROI. |
| Prometheus or OpenTelemetry          | Structured JSON logs to stdout are sufficient. Metrics aggregation is V2. |
| Library-mode integration             | Standalone proxy only. No Python decorator API. |
| LLM or agentic features              | Wrong project for that. |
| Multi-tenancy                        | Schema has a `tenant_id` placeholder, unused. |
| Kubernetes manifests                 | Render handles deployment. Kubernetes is overkill. |
| Custom admin API                     | No `/admin` endpoints. SQLite browser is the admin UI. |
| Per-tenant rate limiting             | Out of scope. The single API key is the auth boundary, not rate limit. |
| Auth beyond a shared secret          | Single env var API key. JWTs, rotation, OAuth are V2. |
| Streaming response support           | Buffered responses only. Streaming complicates the cache model. |
| Multipart / file upload support      | JSON and form bodies only for v1. |
| GraphQL upstream support             | REST upstream only. |

---

## 7. Open Questions

Things the design does not yet have a final answer for. These should be
resolved before the relevant sprint, or explicitly punted to V2 with a
DECISIONS.md entry.

1. **What happens when the upstream returns `4xx`?** Currently planned: cache
   the response (state `completed`). Reasoning: `4xx` is a client bug, and
   caching it stops the retry loop. But this means a typo in a request body
   that causes `400` will be cached for 24h with that key. Acceptable for v1.
   _Resolution target: S1, document in DECISIONS.md._

2. **How are query strings handled in the fingerprint?** Currently planned:
   not included. The path goes into the fingerprint without query string.
   Risk: two requests with the same key, same body, different query strings
   will collide. _Resolution target: S1.11, document in DECISIONS.md. If
   choosing to include, document explicitly._

3. **What's the maximum body size we accept?** No limit currently. Risk: a
   client could send a 100 MB body and exhaust memory. _Resolution target:
   S2 or punt to V2 with DECISIONS.md entry._

4. **What happens if SQLite is corrupted?** No recovery plan beyond restart.
   _Resolution target: V2._

5. **Should `X-Idempotent-Replay: true` be on by default, or behind a
   debug flag?** Currently on always. Reveals cache-hit status to clients,
   which is useful but slightly leaks internals. _Resolution: keep on, this
   is the canonical behavior across Stripe / Razorpay._

---

## Appendix A — Glossary

- **Idempotent.** An operation is idempotent if executing it multiple times
  has the same effect as executing it once.
- **Fingerprint.** SHA-256 hash of `(method, path, body)`. Uniquely
  identifies "the same request" semantically.
- **In-flight.** State of a record while the upstream call is in progress.
  Concurrent requests with the same key see this state and return `409`.
- **TTL.** Time-to-live. Each record has a 24-hour TTL by default; expired
  records are deleted by the background eviction loop.
- **Upstream.** The downstream HTTP service that the proxy forwards
  requests to. Configured via `UPSTREAM_URL` environment variable.

---

## Appendix B — References

- Stripe Engineering — Designing robust and predictable APIs with idempotency.
  https://stripe.com/blog/idempotency
- Stripe API Reference — Idempotent Requests.
  https://docs.stripe.com/api/idempotent_requests
- Marc Brooker — Idempotency in DynamoDB.
  https://brooker.co.za/blog/2025/10/15/dynamodb-idempotency.html
- AWS Builders' Library — Avoiding overload in distributed systems.
  https://aws.amazon.com/builders-library/avoiding-fallback-in-distributed-systems/
