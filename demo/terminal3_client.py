"""
TERMINAL 3 — Client
====================
Simulates a client sending requests to the Argus idempotency layer.
Run each scenario separately to walk through the demo step by step.

Make sure Terminal 1 and Terminal 2 are running before starting here.

USAGE:
    python demo/terminal3_client.py [scenario]

SCENARIOS:
    1   First request          — new key, upstream gets hit
    2   Duplicate request      — same key, cached replay
    3   Different body         — same key, different amount → 422
    4   Upstream 500 + retry   — 5xx not cached, retry succeeds
    5   Wrong API key          — auth check → 401
    6   DB state               — inspect all records in SQLite

EXAMPLE:
    python demo/terminal3_client.py 1
    python demo/terminal3_client.py 2
    python demo/terminal3_client.py 3
"""

import sys
import pathlib
import uuid
import httpx

# ── Config ────────────────────────────────────────────────────────────────
SERVICE   = "http://localhost:8000"
API_KEY   = "dev-secret"
KEY_FILE  = "demo/.last_key"
FORCE_500 = "demo/.force_500"

# ── Colors ────────────────────────────────────────────────────────────────
G = "\033[92m"; R = "\033[91m"; Y = "\033[93m"; C = "\033[96m"; B = "\033[1m"; X = "\033[0m"

# ── Helpers ───────────────────────────────────────────────────────────────
def header(title, subtitle=""):
    print(f"\n{B}{'═'*58}{X}")
    print(f"{B}  {title}{X}")
    if subtitle:
        print(f"  {Y}{subtitle}{X}")
    print(f"{B}{'═'*58}{X}\n")

def show_response(label, r):
    replay  = r.headers.get("x-idempotent-replay", "—")
    req_id  = r.headers.get("x-request-id", "—")
    sc      = G if r.status_code < 400 else R
    print(f"  {B}{label}{X}")
    print(f"  {'─'*50}")
    print(f"  Status             : {sc}{B}{r.status_code}{X}")
    try:
        print(f"  Body               : {r.json()}")
    except Exception:
        print(f"  Body               : {r.text}")
    print(f"  x-idempotent-replay: {Y}{replay}{X}")
    print(f"  x-request-id       : {C}{req_id}{X}")

def save_key(key):
    with open(KEY_FILE, "w") as f:
        f.write(key)

def load_key():
    try:
        with open(KEY_FILE) as f:
            return f.read().strip()
    except FileNotFoundError:
        print(f"\n  {R}No saved key found. Run scenario 1 first.{X}\n")
        sys.exit(1)

def h(key):
    return {
        "X-API-Key": API_KEY,
        "Idempotency-Key": key,
        "Content-Type": "application/json",
    }


# ── Scenario 1 — First request ────────────────────────────────────────────
def scenario_1():
    header(
        "SCENARIO 1 — First Request",
        "New key generated → should hit upstream (watch Terminal 1)"
    )

    key  = str(uuid.uuid4())
    body = '{"amount": 500, "currency": "INR"}'
    save_key(key)

    print(f"  Idempotency-Key : {C}{key}{X}")
    print(f"  Body            : {body}")
    print(f"\n  Sending → POST {SERVICE}/proxy/charge ...\n")

    r = httpx.post(f"{SERVICE}/proxy/charge", headers=h(key), content=body)
    show_response("Response", r)

    print(f"""
  {G}{B}✓ Fresh request completed.{X}
  Key saved to demo/.last_key for scenarios 2 and 3.

  → Check Terminal 1 — you should see [HIT #N] printed there.
  → Check Terminal 2 — state transition: new record → in_flight → completed.
""")


# ── Scenario 2 — Duplicate (same key, same body) ──────────────────────────
def scenario_2():
    header(
        "SCENARIO 2 — Duplicate Request (Replay)",
        "Same key + same body → cached response, upstream NOT called"
    )

    key  = load_key()
    body = '{"amount": 500, "currency": "INR"}'

    print(f"  Idempotency-Key : {C}{key}{X}  (same as scenario 1)")
    print(f"  Body            : {body}  (identical)")
    print(f"\n  Sending → POST {SERVICE}/proxy/charge ...\n")

    r = httpx.post(f"{SERVICE}/proxy/charge", headers=h(key), content=body)
    show_response("Response", r)

    replay = r.headers.get("x-idempotent-replay")
    if replay == "true":
        print(f"""
  {G}{B}✓ PASS — cached response returned.{X}
  Header x-idempotent-replay: true confirms this was a replay.

  → Check Terminal 1 — NO new hit should have appeared.
  → Check Terminal 2 — state=completed → replay logged.
""")
    else:
        print(f"\n  {R}x-idempotent-replay header missing — unexpected.{X}\n")


# ── Scenario 3 — Same key, different body → 422 ───────────────────────────
def scenario_3():
    header(
        "SCENARIO 3 — Same Key, Different Body",
        "Fingerprint mismatch → 422 Unprocessable Entity"
    )

    key           = load_key()
    original_body = '{"amount": 500, "currency": "INR"}'
    tampered_body = '{"amount": 9999, "currency": "INR"}'

    print(f"  Idempotency-Key : {C}{key}{X}  (same as scenario 1)")
    print(f"  Original body   : {original_body}")
    print(f"  Sending body    : {Y}{tampered_body}{X}  ← tampered amount!")
    print(f"\n  Sending → POST {SERVICE}/proxy/charge ...\n")

    r = httpx.post(f"{SERVICE}/proxy/charge", headers=h(key), content=tampered_body)
    show_response("Response", r)

    if r.status_code == 422:
        detail = r.json().get("detail", {})
        print(f"""
  {G}{B}✓ PASS — request rejected with 422.{X}
  Error : {detail.get('error')}
  Reason: {detail.get('message')}

  The SHA-256 fingerprint of the original body is stored in DB.
  Any attempt to reuse the same key with different data is rejected.
  This prevents accidental double-charge with a modified amount.

  → Terminal 1 — NO upstream hit (rejected before forwarding).
  → Terminal 2 — fingerprint mismatch logged.
""")
    else:
        print(f"\n  {R}Expected 422, got {r.status_code}.{X}\n")


# ── Scenario 4 — Upstream 500 + retry ────────────────────────────────────
def scenario_4():
    header(
        "SCENARIO 4 — Upstream 500 → Not Cached → Retry Succeeds",
        "5xx is never cached. State: failed → retryable"
    )

    key  = str(uuid.uuid4())
    body = '{"amount": 500, "currency": "INR"}'

    print(f"  Idempotency-Key : {C}{key}{X}  (fresh key)")
    print(f"  Body            : {body}\n")

    # Request 1 — force upstream to fail
    open(FORCE_500, "w").close()
    print(f"  {Y}[flag set] Terminal 1 upstream will return 500 on next hit{X}")
    print(f"\n  → Request 1 (expect 500) ...\n")

    r1 = httpx.post(f"{SERVICE}/proxy/charge", headers=h(key), content=body)
    show_response("Request 1", r1)

    # Request 2 — retry, upstream now returns 200
    print(f"\n  → Request 2 — retry same key (expect 200, state: failed → completed) ...\n")

    r2 = httpx.post(f"{SERVICE}/proxy/charge", headers=h(key), content=body)
    show_response("Request 2 (retry)", r2)

    if r1.status_code == 500 and r2.status_code == 200:
        print(f"""
  {G}{B}✓ PASS — 5xx was NOT cached. Retry reached upstream and succeeded.{X}

  State machine for this key:
    (none) → in_flight → failed    ← after request 1 (500)
    failed → in_flight → completed ← after request 2 (200)

  → Terminal 1 — should show TWO hits for this request.
  → Terminal 2 — state transitions logged both times.
""")
    else:
        print(f"\n  {R}Unexpected: r1={r1.status_code} r2={r2.status_code}{X}\n")


# ── Scenario 5 — Wrong API key → 401 ─────────────────────────────────────
def scenario_5():
    header(
        "SCENARIO 5 — Wrong API Key",
        "Auth check → 401 Unauthorized, upstream never reached"
    )

    key  = str(uuid.uuid4())
    body = '{"amount": 500, "currency": "INR"}'

    print(f"  Idempotency-Key : {C}{key}{X}")
    print(f"  X-API-Key       : {Y}totally-wrong-key{X}  ← bad key")
    print(f"\n  Sending → POST {SERVICE}/proxy/charge ...\n")

    r = httpx.post(
        f"{SERVICE}/proxy/charge",
        headers={
            "X-API-Key": "totally-wrong-key",
            "Idempotency-Key": key,
            "Content-Type": "application/json",
        },
        content=body,
    )
    show_response("Response", r)

    if r.status_code == 401:
        print(f"""
  {G}{B}✓ PASS — rejected at the auth layer with 401.{X}

  → Terminal 1 — NO upstream hit (rejected before forwarding).
  → Terminal 2 — auth failure logged, no DB record created.
""")
    else:
        print(f"\n  {R}Expected 401, got {r.status_code}.{X}\n")


# ── Scenario 6 — DB state ─────────────────────────────────────────────────
def scenario_6():
    header(
        "SCENARIO 6 — Database State",
        "All idempotency records stored in SQLite"
    )

    import sqlite3
    db = pathlib.Path(__file__).resolve().parent.parent / "data" / "idempotency.db"

    if not db.exists():
        print(f"  {Y}No DB file found. Run scenarios 1-5 first.{X}\n")
        return

    con  = sqlite3.connect(str(db))
    rows = con.execute("""
        SELECT key, state, upstream_method, upstream_path,
               response_status, fingerprint, created_at, expires_at
        FROM   idempotencyrecord
        ORDER  BY created_at
    """).fetchall()
    con.close()

    if not rows:
        print(f"  {Y}No records yet. Run scenarios 1-5 first.{X}\n")
        return

    print(f"  Total records : {B}{len(rows)}{X}\n")

    for i, row in enumerate(rows, 1):
        key, state, method, path, status, fp, created, expires = row
        sc = G if state == "completed" else (R if state == "failed" else Y)
        print(f"  {B}Record {i}{X}")
        print(f"  {'─'*54}")
        print(f"  key         : {C}{key}{X}")
        print(f"  state       : {sc}{B}{state}{X}")
        print(f"  request     : {method} /{path}")
        print(f"  http status : {status or '—'}")
        print(f"  fingerprint : {fp[:20]}...  (SHA-256)")
        print(f"  created     : {created}")
        print(f"  expires     : {expires}")
        print()

    print(f"  {B}State meanings:{X}")
    print(f"    {G}completed{X}  → response cached, replayed on retry")
    print(f"    {R}failed{X}     → upstream returned 5xx, key is retryable")
    print(f"    {Y}in_flight{X}  → request currently being processed\n")


# ── Dispatch ──────────────────────────────────────────────────────────────
SCENARIOS = {
    "1": scenario_1,
    "2": scenario_2,
    "3": scenario_3,
    "4": scenario_4,
    "5": scenario_5,
    "6": scenario_6,
}

MENU = f"""
{B}{'═'*58}{X}
{B}  TERMINAL 3 — Client{X}
{B}{'═'*58}{X}

  Usage: python demo/terminal3_client.py [scenario]

  Scenarios:
    {B}1{X}  First request          → new key, upstream hit
    {B}2{X}  Duplicate request      → same key, replay (no upstream hit)
    {B}3{X}  Different body         → same key, 422 fingerprint mismatch
    {B}4{X}  Upstream 500 + retry   → 5xx not cached, retry succeeds
    {B}5{X}  Wrong API key          → 401 unauthorized
    {B}6{X}  DB state               → inspect all SQLite records

  Tip: Run 1 → 2 → 3 in order to tell the full story.
       Run 4 separately with a fresh key.
"""

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(MENU)
        sys.exit(0)

    scenario = sys.argv[1].strip()
    if scenario not in SCENARIOS:
        print(f"\n  {R}Unknown scenario '{scenario}'. Choose 1-6.{X}")
        print(MENU)
        sys.exit(1)

    SCENARIOS[scenario]()
