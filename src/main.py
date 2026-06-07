"""
Idempotency Service — v1
========================
A reverse proxy that guarantees at-most-once upstream execution for any
request carrying an `Idempotency-Key` header.

Key design points (all documented in docs/DECISIONS.md):
  - asyncio.Lock per key, two-phase: lock→insert→release→upstream→lock→update
  - SQLite via SQLModel for record storage
  - Background eviction every 60 s; crash recovery on startup
  - Authentication via X-API-Key header (single shared secret)
  - Request tracing via X-Request-ID header
"""
import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session, select

from src.config import settings
from src.db import get_session, init_db
from src.eviction import evict_expired, eviction_loop, recover_in_flight
from src.fingerprint import compute_fingerprint
from src.locks import get_lock
from src.models import IdempotencyRecord

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("idempotency")

# ---------------------------------------------------------------------------
# Lifespan — startup / shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Create tables
    init_db()
    logger.info("DB initialised")

    # 2. Crash recovery: any in_flight record older than timeout → failed
    from src.db import get_engine
    with Session(get_engine()) as session:
        recovered = recover_in_flight(session)
    if recovered:
        logger.warning("startup recovery: transitioned %d in_flight → failed", recovered)

    # 3. Start background eviction loop
    eviction_task = asyncio.create_task(eviction_loop())
    logger.info("eviction loop started")

    yield  # application runs here

    eviction_task.cancel()
    try:
        await eviction_task
    except asyncio.CancelledError:
        pass
    logger.info("shutdown complete")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Argus — Idempotency Service",
    description=(
        "A reverse proxy that guarantees at-most-once upstream execution "
        "for any request carrying an Idempotency-Key header."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Middleware — Request ID injection
# ---------------------------------------------------------------------------

@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------

def verify_api_key(x_api_key: str = Header(..., alias="X-API-Key")):
    if x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


# ---------------------------------------------------------------------------
# Health check (no auth required)
# ---------------------------------------------------------------------------

@app.get("/health", tags=["ops"])
async def health():
    """Liveness probe. Returns 200 OK if the service is running."""
    return {"status": "ok", "version": "1.0.0"}


# ---------------------------------------------------------------------------
# Proxy handler
# ---------------------------------------------------------------------------

@app.api_route(
    "/proxy/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    tags=["proxy"],
    dependencies=[Depends(verify_api_key)],
)
async def proxy(
    path: str,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    session: Session = Depends(get_session),
):
    """
    Core idempotency proxy.

    Flow (cache miss):
      1. Compute fingerprint.
      2. Acquire per-key lock.
      3. Look up record. Handle cache hit / state=in_flight / fingerprint mismatch.
      4. Insert record state=in_flight. Release lock.
      5. Forward request to upstream.
      6. Re-acquire lock. Update record state=completed|failed. Release lock.
      7. Return upstream response.

    Flow (cache hit):
      Steps 1-3, then return stored response with X-Idempotent-Replay: true.
    """
    body = await request.body()
    fingerprint = compute_fingerprint(request.method, path, body)

    # --- Phase 1: lock → lookup/insert ---
    lock = await get_lock(idempotency_key)

    async with lock:
        record = session.get(IdempotencyRecord, idempotency_key)

        if record is not None:
            # Fingerprint mismatch — same key, different request body
            if record.fingerprint != fingerprint:
                logger.warning(
                    "key=%s fingerprint mismatch existing=%s incoming=%s",
                    idempotency_key,
                    record.fingerprint[:8],
                    fingerprint[:8],
                )
                raise HTTPException(
                    status_code=422,
                    detail={
                        "error": "idempotency_key_reuse",
                        "message": (
                            "The Idempotency-Key has already been used with a different "
                            "request body. Generate a new key for this request."
                        ),
                    },
                )

            # Another request for this key is already in flight
            if record.state == "in_flight":
                logger.info("key=%s state=in_flight → 409", idempotency_key)
                return JSONResponse(
                    status_code=409,
                    content={
                        "error": "request_in_flight",
                        "message": (
                            "A request with this Idempotency-Key is already being processed. "
                            "Retry after the suggested interval."
                        ),
                        "retry_after": settings.in_flight_timeout_seconds,
                    },
                )

            # Cache hit — return stored response
            if record.state == "completed":
                logger.info("key=%s state=completed → replay", idempotency_key)
                stored_headers = json.loads(record.response_headers or "{}")
                stored_headers["X-Idempotent-Replay"] = "true"
                return Response(
                    content=record.response_body or "",
                    status_code=record.response_status or 200,
                    headers=stored_headers,
                )

            # state == "failed" — allow retry (fall through to re-insert below)
            logger.info("key=%s state=failed → allowing retry", idempotency_key)
            record.state = "in_flight"
            record.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.add(record)
            session.commit()

        else:
            # First time this key is seen → insert in_flight record
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            record = IdempotencyRecord(
                key=idempotency_key,
                fingerprint=fingerprint,
                state="in_flight",
                upstream_method=request.method,
                upstream_path=path,
                created_at=now,
                updated_at=now,
                expires_at=now + timedelta(seconds=settings.record_ttl_seconds),
            )
            session.add(record)
            session.commit()
            logger.info("key=%s new record created state=in_flight", idempotency_key)

    # --- Phase 2: forward to upstream (lock NOT held) ---
    upstream_url = f"{settings.upstream_url.rstrip('/')}/{path}"

    # Forward all headers except Idempotency-Key and X-API-Key (strip proxy headers)
    forward_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in ("idempotency-key", "x-api-key", "host", "content-length")
    }

    # Include query params
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    try:
        async with httpx.AsyncClient(timeout=settings.in_flight_timeout_seconds) as client:
            upstream_response = await client.request(
                method=request.method,
                url=upstream_url,
                headers=forward_headers,
                content=body,
            )
        upstream_status = upstream_response.status_code
        upstream_body = upstream_response.text
        upstream_headers = dict(upstream_response.headers)
        # Remove hop-by-hop headers
        for h in ("transfer-encoding", "connection", "keep-alive", "content-encoding"):
            upstream_headers.pop(h, None)

        # 5xx → failed (retryable). 2xx/4xx → completed (cached).
        new_state = "failed" if upstream_status >= 500 else "completed"

    except (httpx.TimeoutException, httpx.ConnectError) as exc:
        logger.error("key=%s upstream error: %s", idempotency_key, exc)
        upstream_status = None
        upstream_body = None
        upstream_headers = {}
        new_state = "failed"

    # --- Phase 3: re-acquire lock → update record ---
    async with lock:
        # Re-fetch record in case session expired
        record = session.get(IdempotencyRecord, idempotency_key)
        if record is None:
            # Should not happen; defensive guard
            logger.error("key=%s record disappeared between phases", idempotency_key)
        else:
            record.state = new_state
            record.response_status = upstream_status
            record.response_body = upstream_body
            record.response_headers = json.dumps(upstream_headers)
            record.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.add(record)
            session.commit()
            logger.info("key=%s state→%s upstream_status=%s", idempotency_key, new_state, upstream_status)

    # Return upstream error details to client
    if new_state == "failed":
        if upstream_status is None:
            return JSONResponse(
                status_code=502,
                content={
                    "error": "upstream_unreachable",
                    "message": "Could not reach the upstream service. The key is retryable.",
                },
            )
        # 5xx passthrough
        return Response(
            content=upstream_body or "",
            status_code=upstream_status,
            headers=upstream_headers,
        )

    return Response(
        content=upstream_body or "",
        status_code=upstream_status,
        headers=upstream_headers,
    )
