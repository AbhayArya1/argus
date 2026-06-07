"""
TERMINAL 1 — Mock Upstream Server
===================================
This is the REAL service sitting behind the idempotency layer.
It represents your actual business logic (payment processor, order service, etc.)

Start this FIRST and keep it running.

    python demo/terminal1_upstream.py

What it does:
  - Accepts any HTTP request on port 9999
  - Prints every hit with method, path, and body
  - Returns a fake charge response with a random txn_id
  - Supports a forced 500 mode (triggered by terminal3 scenarios)
"""

import os
import random
import sys
import pathlib

# ensure project root is importable
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# ── Config ────────────────────────────────────────────────────────────────
PORT       = 9999
FORCE_FILE = "demo/.force_500"   # terminal3 creates this to simulate a crash

# ── Colors ────────────────────────────────────────────────────────────────
G = "\033[92m"; Y = "\033[93m"; R = "\033[91m"; C = "\033[96m"; B = "\033[1m"; X = "\033[0m"

# ── App ───────────────────────────────────────────────────────────────────
app = FastAPI(title="Mock Upstream")

hit_count = 0

@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def catch_all(path: str, request: Request):
    global hit_count
    body = await request.body()
    body_str = body.decode() or "(empty)"

    # Forced 500 — terminal3 creates this flag to simulate upstream failure
    if os.path.exists(FORCE_FILE):
        os.remove(FORCE_FILE)
        hit_count += 1
        print(f"\n  {R}{B}[HIT #{hit_count}] FORCED 500{X}")
        print(f"  {R}{request.method} /{path}{X}")
        print(f"  body : {body_str}")
        print(f"  {R}← returning 500 Internal Server Error{X}")
        return JSONResponse(
            status_code=500,
            content={"error": "upstream_crashed", "message": "simulated server error"}
        )

    hit_count += 1
    txn_id = f"txn_{random.randint(1000, 9999)}"
    print(f"\n  {G}{B}[HIT #{hit_count}] REQUEST RECEIVED{X}")
    print(f"  {G}{request.method} /{path}{X}")
    print(f"  body   : {body_str}")
    print(f"  {G}← returning 200  txn_id={txn_id}{X}")
    return {"status": "charged", "txn_id": txn_id}


# ── Entry point ───────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"\n{B}{'═'*52}{X}")
    print(f"{B}  TERMINAL 1 — Mock Upstream Server{X}")
    print(f"{B}{'═'*52}{X}")
    print(f"\n  Listening on  : {C}http://localhost:{PORT}{X}")
    print(f"  Role          : The real business service (payment processor)")
    print(f"  Watch this    : Every upstream hit prints here")
    print(f"\n  {Y}Waiting for requests...{X}\n")

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
