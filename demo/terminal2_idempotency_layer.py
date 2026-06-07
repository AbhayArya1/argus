"""
TERMINAL 2 — Argus Idempotency Layer
=======================================
This is the idempotency proxy that sits between the client and upstream.
It intercepts every request, checks the Idempotency-Key, and either:
  - Forwards to upstream (first time)
  - Returns cached response (duplicate)
  - Rejects with 422 (key reuse with different body)
  - Rejects with 409 (concurrent duplicate)

Start this AFTER terminal1. Keep it running.

    python demo/terminal2_idempotency_layer.py

What you'll see:
  - DB initialised on startup
  - Every request logged with key, state transition, and decision
  - Eviction loop running in background
"""

import os
import sys
import pathlib

# ensure project root is importable
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["UPSTREAM_URL"] = "http://localhost:9999"
os.environ["API_KEY"]      = "dev-secret"

import uvicorn

# ── Colors ────────────────────────────────────────────────────────────────
G = "\033[92m"; Y = "\033[93m"; C = "\033[96m"; B = "\033[1m"; X = "\033[0m"

# ── Entry point ───────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"\n{B}{'═'*52}{X}")
    print(f"{B}  TERMINAL 2 — Argus Idempotency Layer{X}")
    print(f"{B}{'═'*52}{X}")
    print(f"\n  Listening on  : {C}http://localhost:8000{X}")
    print(f"  Upstream      : {C}http://localhost:9999{X}")
    print(f"  API Key       : {C}dev-secret{X}")
    print(f"  Swagger UI    : {C}http://localhost:8000/docs{X}")
    print(f"\n  Role          : Idempotency proxy — deduplicates retried requests")
    print(f"  Watch this    : Key lookups, state transitions, cache hits\n")

    from src.main import app
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
