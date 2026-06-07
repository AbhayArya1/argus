from datetime import datetime
from sqlmodel import SQLModel, Field
from typing import Optional


class IdempotencyRecord(SQLModel, table=True):
    """
    Idempotency records table.

    state machine: (none) -> in_flight -> completed | failed
                   failed -> in_flight  (retry allowed)
                   completed -> (deleted by eviction, never retried)
    """
    __tablename__ = "idempotencyrecord"

    key: str = Field(primary_key=True)
    fingerprint: str
    state: str  # in_flight | completed | failed
    upstream_method: str
    upstream_path: str
    response_status: Optional[int] = Field(default=None)
    response_body: Optional[str] = Field(default=None)
    response_headers: Optional[str] = Field(default=None)
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
