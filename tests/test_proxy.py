"""
Test suite — all 6 core invariants from DESIGN.md.

Invariant 1  At-most-once upstream execution.
Invariant 2  Fingerprint is the equality predicate (same key + different body → 422).
Invariant 3  In-flight requests return 409 immediately (non-blocking).
Invariant 4  Crash recovery: stuck in_flight → failed on startup.
Invariant 5  5xx is never cached (retryable).
Invariant 6  Storage growth is bounded (eviction removes expired records).
"""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
from httpx import Response as HttpxResponse
from sqlmodel import Session

from src.fingerprint import compute_fingerprint
from src.models import IdempotencyRecord

H = {"X-API-Key": "test-key", "Idempotency-Key": "key-001"}
BODY = json.dumps({"amount": 2000, "currency": "INR"}).encode()


def mock_upstream(status=200, body=None):
    """AsyncMock that returns a canned httpx.Response."""
    return AsyncMock(return_value=HttpxResponse(status, json=body or {"ok": True}))


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def test_missing_api_key_returns_422(client):
    r = client.post("/proxy/charge", headers={"Idempotency-Key": "k1"}, content=BODY)
    assert r.status_code == 422


def test_wrong_api_key_returns_401(client):
    r = client.post("/proxy/charge", headers={"X-API-Key": "bad-key", "Idempotency-Key": "k1"}, content=BODY)
    assert r.status_code == 401


def test_missing_idempotency_key_returns_422(client):
    r = client.post("/proxy/charge", headers={"X-API-Key": "test-key"}, content=BODY)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Invariant 1 — At-most-once upstream execution
# ---------------------------------------------------------------------------

def test_cache_hit_upstream_called_once(client):
    """Same key twice → upstream called exactly once; second response is a replay."""
    mock = mock_upstream(200, {"charged": True})
    with patch.object(httpx.AsyncClient, "request", mock):
        r1 = client.post("/proxy/charge", headers=H, content=BODY)
        r2 = client.post("/proxy/charge", headers=H, content=BODY)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert mock.call_count == 1
    assert r2.headers.get("x-idempotent-replay") == "true"


def test_replay_body_matches_original(client):
    """Replayed response body must be byte-for-byte identical to original."""
    mock = mock_upstream(201, {"id": "ch_abc123", "status": "created"})
    with patch.object(httpx.AsyncClient, "request", mock):
        r1 = client.post("/proxy/charge", headers=H, content=BODY)
        r2 = client.post("/proxy/charge", headers=H, content=BODY)

    assert r1.status_code == r2.status_code == 201
    assert r1.json() == r2.json()


def test_different_keys_both_reach_upstream(client):
    """Two requests with distinct keys must each hit the upstream once."""
    mock = mock_upstream(200)
    with patch.object(httpx.AsyncClient, "request", mock):
        client.post("/proxy/charge", headers={"X-API-Key": "test-key", "Idempotency-Key": "key-A"}, content=BODY)
        client.post("/proxy/charge", headers={"X-API-Key": "test-key", "Idempotency-Key": "key-B"}, content=BODY)

    assert mock.call_count == 2


# ---------------------------------------------------------------------------
# Invariant 2 — Fingerprint is the equality predicate
# ---------------------------------------------------------------------------

def test_same_key_different_body_returns_422(client):
    """Reusing a key with a different body is a client error (422)."""
    mock = mock_upstream(200)
    with patch.object(httpx.AsyncClient, "request", mock):
        r1 = client.post("/proxy/charge", headers=H, content=b'{"amount":100}')
        r2 = client.post("/proxy/charge", headers=H, content=b'{"amount":999}')

    assert r1.status_code == 200
    assert r2.status_code == 422
    assert r2.json()["detail"]["error"] == "idempotency_key_reuse"


# ---------------------------------------------------------------------------
# Invariant 3 — In-flight returns 409
# ---------------------------------------------------------------------------

def test_in_flight_record_returns_409(client, test_engine):
    """A pre-inserted in_flight record returns 409 to the duplicate request."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    fp = compute_fingerprint("POST", "charge", BODY)
    with Session(test_engine) as session:
        session.add(IdempotencyRecord(
            key="inflight-key", fingerprint=fp, state="in_flight",
            upstream_method="POST", upstream_path="charge",
            created_at=now, updated_at=now, expires_at=now + timedelta(hours=24),
        ))
        session.commit()

    r = client.post(
        "/proxy/charge",
        headers={"X-API-Key": "test-key", "Idempotency-Key": "inflight-key"},
        content=BODY,
    )
    assert r.status_code == 409
    data = r.json()
    assert data["error"] == "request_in_flight"
    assert "retry_after" in data


# ---------------------------------------------------------------------------
# Invariant 4 — Crash recovery
# ---------------------------------------------------------------------------

def test_recover_in_flight_older_than_timeout(test_engine):
    """Records stuck in_flight beyond IN_FLIGHT_TIMEOUT_SECONDS must become failed."""
    from src.eviction import recover_in_flight
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=120)
    with Session(test_engine) as s:
        s.add(IdempotencyRecord(
            key="crashed", fingerprint="fp", state="in_flight",
            upstream_method="POST", upstream_path="charge",
            created_at=old, updated_at=old, expires_at=old + timedelta(hours=24),
        ))
        s.commit()
        count = recover_in_flight(s)
    assert count == 1
    with Session(test_engine) as s:
        assert s.get(IdempotencyRecord, "crashed").state == "failed"


def test_recent_in_flight_not_recovered(test_engine):
    """A freshly created in_flight record must NOT be recovered."""
    from src.eviction import recover_in_flight
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with Session(test_engine) as s:
        s.add(IdempotencyRecord(
            key="fresh", fingerprint="fp", state="in_flight",
            upstream_method="POST", upstream_path="charge",
            created_at=now, updated_at=now, expires_at=now + timedelta(hours=24),
        ))
        s.commit()
        count = recover_in_flight(s)
    assert count == 0


# ---------------------------------------------------------------------------
# Invariant 5 — 5xx is never cached
# ---------------------------------------------------------------------------

def test_5xx_not_cached_allows_retry(client):
    """5xx leaves state=failed; the same key can be retried and reaches upstream again."""
    calls = []

    async def side_effect(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return HttpxResponse(500, json={"error": "boom"})
        return HttpxResponse(200, json={"ok": True})

    mock = AsyncMock(side_effect=side_effect)
    with patch.object(httpx.AsyncClient, "request", mock):
        r1 = client.post("/proxy/charge", headers=H, content=BODY)
        r2 = client.post("/proxy/charge", headers=H, content=BODY)

    assert r1.status_code == 500
    assert r2.status_code == 200
    assert len(calls) == 2
    assert r2.headers.get("x-idempotent-replay") is None


def test_4xx_is_cached_not_retried(client):
    """4xx is a client error — cached immediately, subsequent requests get replay."""
    mock = mock_upstream(400, {"error": "bad_request"})
    with patch.object(httpx.AsyncClient, "request", mock):
        r1 = client.post("/proxy/charge", headers=H, content=BODY)
        r2 = client.post("/proxy/charge", headers=H, content=BODY)

    assert r1.status_code == r2.status_code == 400
    assert mock.call_count == 1
    assert r2.headers.get("x-idempotent-replay") == "true"


# ---------------------------------------------------------------------------
# Invariant 6 — Storage bounded by eviction
# ---------------------------------------------------------------------------

def test_eviction_deletes_expired_records(test_engine):
    from src.eviction import evict_expired
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)
    with Session(test_engine) as s:
        s.add(IdempotencyRecord(
            key="expired", fingerprint="fp", state="completed",
            upstream_method="POST", upstream_path="charge",
            response_status=200, response_body='{"ok":true}', response_headers="{}",
            created_at=old, updated_at=old, expires_at=old,
        ))
        s.commit()
        deleted = evict_expired(s)
    assert deleted == 1
    with Session(test_engine) as s:
        assert s.get(IdempotencyRecord, "expired") is None


def test_eviction_keeps_live_records(test_engine):
    from src.eviction import evict_expired
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with Session(test_engine) as s:
        s.add(IdempotencyRecord(
            key="live", fingerprint="fp", state="completed",
            upstream_method="POST", upstream_path="charge",
            response_status=200, response_body='{"ok":true}', response_headers="{}",
            created_at=now, updated_at=now, expires_at=now + timedelta(hours=23),
        ))
        s.commit()
        deleted = evict_expired(s)
    assert deleted == 0


# ---------------------------------------------------------------------------
# State machine — failed allows retry
# ---------------------------------------------------------------------------

def test_failed_record_is_retryable(client, test_engine):
    """state=failed record must allow a new attempt (re-enters in_flight → completed)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    fp = compute_fingerprint("POST", "charge", BODY)
    with Session(test_engine) as s:
        s.add(IdempotencyRecord(
            key="retry-key", fingerprint=fp, state="failed",
            upstream_method="POST", upstream_path="charge",
            created_at=now, updated_at=now, expires_at=now + timedelta(hours=24),
        ))
        s.commit()

    mock = mock_upstream(200, {"retry": "ok"})
    with patch.object(httpx.AsyncClient, "request", mock):
        r = client.post(
            "/proxy/charge",
            headers={"X-API-Key": "test-key", "Idempotency-Key": "retry-key"},
            content=BODY,
        )
    assert r.status_code == 200
    assert r.json()["retry"] == "ok"


# ---------------------------------------------------------------------------
# Fingerprint unit tests
# ---------------------------------------------------------------------------

def test_fingerprint_deterministic():
    assert compute_fingerprint("POST", "/charge", b"body") == compute_fingerprint("POST", "/charge", b"body")


def test_fingerprint_body_sensitive():
    assert compute_fingerprint("POST", "/charge", b"a") != compute_fingerprint("POST", "/charge", b"b")


def test_fingerprint_method_sensitive():
    assert compute_fingerprint("POST", "/charge", b"") != compute_fingerprint("PUT", "/charge", b"")


def test_fingerprint_is_64_char_hex():
    fp = compute_fingerprint("POST", "/charge", b"x")
    assert len(fp) == 64 and all(c in "0123456789abcdef" for c in fp)
