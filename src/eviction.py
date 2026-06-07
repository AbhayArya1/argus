"""
Background eviction loop.

Runs every `eviction_interval_seconds` (default: 60s).
Deletes records where expires_at < now().
Also transitions `in_flight` records that have been stuck for more than
`in_flight_timeout_seconds` to `failed` (crash recovery, Invariant 4).
"""
import asyncio
import logging
from datetime import datetime, timezone

from sqlmodel import Session, select

from src.config import settings
from src.db import get_engine
from src.models import IdempotencyRecord

logger = logging.getLogger("idempotency.eviction")


def recover_in_flight(session: Session) -> int:
    """
    Transition crashed in_flight records to failed.
    Called on startup AND by the eviction loop.
    """
    cutoff = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.state == "in_flight",
    )
    records = session.exec(stmt).all()
    recovered = 0
    for rec in records:
        age_seconds = (cutoff - rec.updated_at).total_seconds()
        if age_seconds > settings.in_flight_timeout_seconds:
            rec.state = "failed"
            rec.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.add(rec)
            recovered += 1
    if recovered:
        session.commit()
    return recovered


def evict_expired(session: Session) -> int:
    """Delete all records past their expires_at."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    stmt = select(IdempotencyRecord).where(IdempotencyRecord.expires_at < now)
    records = session.exec(stmt).all()
    count = len(records)
    for rec in records:
        session.delete(rec)
    if count:
        session.commit()
    return count


async def eviction_loop():
    """Background task: runs evict_expired + recover_in_flight every interval."""
    while True:
        await asyncio.sleep(settings.eviction_interval_seconds)
        try:
            with Session(get_engine()) as session:
                expired = evict_expired(session)
                recovered = recover_in_flight(session)
            if expired or recovered:
                logger.info(
                    "eviction sweep: deleted=%d recovered_in_flight=%d",
                    expired,
                    recovered,
                )
        except Exception:
            logger.exception("eviction loop error")
