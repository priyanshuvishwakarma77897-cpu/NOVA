import os

from sqlalchemy.engine import make_url


def validate_test_database_url(database_url: str | None, configured_url: str) -> str:
    """Fail closed before integration tests create or delete database objects."""
    if not database_url:
        raise ValueError("TEST_DATABASE_URL is required")
    if os.environ.get("NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE") != "1":
        raise ValueError(
            "Set NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE=1 only for a disposable test database"
        )
    test_url = make_url(database_url)
    app_url = make_url(configured_url)
    if test_url.get_backend_name() != "postgresql":
        raise ValueError("Integration tests require PostgreSQL")
    if (
        test_url.database == app_url.database
        or "test" not in (test_url.database or "").lower()
    ):
        raise ValueError(
            "TEST_DATABASE_URL must name a separate database containing 'test'"
        )
    return database_url
