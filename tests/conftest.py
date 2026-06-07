"""
Shared test fixtures.

Uses Starlette TestClient (sync) which correctly handles:
  - FastAPI lifespan (startup/shutdown)
  - dependency_overrides
  - in-memory SQLite via StaticPool

Each test gets a fresh in-memory engine so tests are fully isolated.
"""
import os
import warnings
import pytest

# Must be set before any src import
os.environ["API_KEY"] = "test-key"
os.environ["UPSTREAM_URL"] = "http://upstream-test"
os.environ["EVICTION_INTERVAL_SECONDS"] = "9999"

from sqlmodel import SQLModel, Session, create_engine
from sqlmodel.pool import StaticPool
from starlette.testclient import TestClient


def _make_engine():
    from src.models import IdempotencyRecord  # noqa: ensures metadata is registered
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture()
def test_engine():
    """Fresh in-memory SQLite engine, isolated per test."""
    import src.db as db_module
    import src.locks as locks_module

    engine = _make_engine()
    db_module._engine = engine
    locks_module._locks = {}

    yield engine

    SQLModel.metadata.drop_all(engine)
    db_module._engine = None


@pytest.fixture()
def client(test_engine):
    """
    Starlette TestClient with get_session overridden to use the test engine.
    Opens/closes the ASGI lifespan (init_db + eviction task) per test.
    """
    from src.main import app
    from src.db import get_session

    def override_get_session():
        with Session(test_engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with TestClient(app, raise_server_exceptions=True) as tc:
            yield tc

    app.dependency_overrides.clear()
