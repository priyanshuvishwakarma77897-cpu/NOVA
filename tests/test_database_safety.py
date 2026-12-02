import pytest

from tests.database_safety import validate_test_database_url


APP_URL = "postgresql+psycopg://nova:password@localhost:5432/nova"
TEST_URL = "postgresql+psycopg://nova:password@localhost:5432/nova_test"


def test_test_database_requires_explicit_destructive_opt_in(monkeypatch):
    monkeypatch.delenv("NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE", raising=False)
    with pytest.raises(ValueError, match="NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE"):
        validate_test_database_url(TEST_URL, APP_URL)


def test_test_database_requires_distinct_named_postgresql(monkeypatch):
    monkeypatch.setenv("NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE", "1")
    with pytest.raises(ValueError, match="separate database"):
        validate_test_database_url(APP_URL, APP_URL)
    with pytest.raises(ValueError, match="PostgreSQL"):
        validate_test_database_url("sqlite:///nova_test.db", APP_URL)
    assert validate_test_database_url(TEST_URL, APP_URL) == TEST_URL
