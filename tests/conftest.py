import os
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import settings
from backend.app.database.base import Base
from backend.app.database.session import get_db
from backend.app.main import app
import backend.app.main as main_module
from backend.app.models import (
    AIQuotaReservation,
    AIUsage,
    AuthSession,
    LoginRateLimit,
    User,
)
from tests.database_safety import validate_test_database_url


@pytest.fixture(scope="session")
def test_session_factory():
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    try:
        database_url = validate_test_database_url(database_url, settings.DATABASE_URL)
    except ValueError as exc:
        pytest.fail(str(exc))

    engine = create_engine(database_url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    # Keep the dedicated test database schema available between test runs.
    engine.dispose()


@pytest.fixture
def clean_test_tables(test_session_factory):
    with test_session_factory.begin() as db:
        db.execute(delete(AIUsage))
        db.execute(delete(AIQuotaReservation))
        db.execute(delete(AuthSession))
        db.execute(delete(LoginRateLimit))
        db.execute(delete(User))


@pytest.fixture
def client(
    test_session_factory, clean_test_tables, monkeypatch
) -> Generator[TestClient, None, None]:
    test_engine = test_session_factory.kw["bind"]
    verify_connectivity = main_module.verify_database_connectivity
    monkeypatch.setattr(
        main_module,
        "verify_database_connectivity",
        lambda: verify_connectivity(test_engine),
    )

    def override_get_db():
        db = test_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(
        app, base_url="http://localhost", client=("127.0.0.1", 50000)
    ) as test_client:
        yield test_client
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture(autouse=True)
def isolate_nonintegration_startup_database_probe(monkeypatch):
    """Keep unit TestClient startup independent of a developer database.

    Integration clients use TEST_DATABASE_URL and replace this stub with a
    real connectivity check against that dedicated test engine.
    """
    monkeypatch.setattr(main_module, "verify_database_connectivity", lambda: None)


@pytest.fixture
def session_factory(test_session_factory, clean_test_tables):
    return test_session_factory
