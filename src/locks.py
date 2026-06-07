"""
Per-key asyncio.Lock registry.

The design uses two-phase locking (documented in DECISIONS.md):
  Phase 1: Acquire lock → check/insert record → set state=in_flight → release lock.
  Phase 2: Forward to upstream (lock NOT held during network I/O).
  Phase 3: Re-acquire lock → update record with response → release lock.

Releasing the lock between phase 1 and phase 2 means concurrent retries for
the same key see the `in_flight` row immediately and return 409 without waiting
for the upstream.  If we held the lock through the upstream call, all retries
would queue behind it — potentially for seconds — which is worse than a fast 409.
"""
import asyncio
from typing import Dict


_locks: Dict[str, asyncio.Lock] = {}
_registry_lock = asyncio.Lock()


async def get_lock(key: str) -> asyncio.Lock:
    """Return (creating if needed) the per-key Lock."""
    async with _registry_lock:
        if key not in _locks:
            _locks[key] = asyncio.Lock()
        return _locks[key]
