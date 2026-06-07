import hashlib


def compute_fingerprint(method: str, path: str, body: bytes) -> str:
    """
    Compute a SHA-256 fingerprint over (method, path, body).

    Headers and query parameters are intentionally excluded:
    - Headers include client-injected noise (User-Agent, X-Forwarded-For) that
      would cause false fingerprint mismatches between semantically identical requests.
    - Query strings are V2 — for v1, same key + same body + different query string
      is an acceptable collision (documented in DECISIONS.md).

    Canonical format: "<METHOD>\n<path>\n<body_bytes>"
    """
    canonical = f"{method.upper()}\n{path}\n".encode() + body
    return hashlib.sha256(canonical).hexdigest()
