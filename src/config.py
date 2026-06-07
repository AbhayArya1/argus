import os


class Settings:
    # Upstream base URL — all proxy requests are forwarded here
    upstream_url: str = os.getenv("UPSTREAM_URL", "http://localhost:9999")

    # API key for authentication (clients must send this in X-API-Key header)
    api_key: str = os.getenv("API_KEY", "dev-secret")

    # TTL for idempotency records (seconds). Default: 24 hours.
    record_ttl_seconds: int = int(os.getenv("RECORD_TTL_SECONDS", str(24 * 3600)))

    # Records stuck in `in_flight` for longer than this are considered crashed.
    # On startup + eviction sweep, they are transitioned to `failed`.
    in_flight_timeout_seconds: int = int(os.getenv("IN_FLIGHT_TIMEOUT_SECONDS", "60"))

    # Eviction loop interval (seconds)
    eviction_interval_seconds: int = int(os.getenv("EVICTION_INTERVAL_SECONDS", "60"))


settings = Settings()
