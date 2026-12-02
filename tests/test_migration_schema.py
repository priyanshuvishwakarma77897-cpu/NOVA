"""Verify the PostgreSQL schema produced by the real Alembic history."""

import os
from pathlib import Path
import re

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import CheckConstraint, create_engine, inspect, text
from sqlalchemy.engine import make_url

from backend.app.core.config import settings
from backend.app.database.base import Base
from tests.database_safety import validate_test_database_url


MIGRATION_TEST_SCHEMA = "nova_migration_verification"



def _normalize_sql(expression: str) -> str:
    expression = expression.lower()

    # PostgreSQL may deparse IN (...) as = ANY (ARRAY[...]).
    expression = re.sub(
        r"(\w+)(?:::text)?\s*=\s*any\s*\(\s*array\[(.*?)\]"
        r"(?:::text\[\])?\s*\)",
        r"\1 IN (\2)",
        expression,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # Ignore PostgreSQL's type casts when comparing equivalent expressions.
    expression = re.sub(
        r"::(?:character varying|text(?:\[\])?)",
        "",
        expression,
        flags=re.IGNORECASE,
    )

    return re.sub(r"[\s()\"]+", "", expression).lower()



@pytest.fixture(scope="module")
def migrated_schema():
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated PostgreSQL test database")

    try:
        database_url = validate_test_database_url(database_url, settings.DATABASE_URL)
    except ValueError as exc:
        pytest.fail(str(exc))
    test_url = make_url(database_url)

    test_engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with test_engine.begin() as connection:
            connection.execute(
                text(f'CREATE SCHEMA IF NOT EXISTS "{MIGRATION_TEST_SCHEMA}"')
            )

        existing_tables = set(
            inspect(test_engine).get_table_names(schema=MIGRATION_TEST_SCHEMA)
        )
        if existing_tables and "alembic_version" not in existing_tables:
            pytest.fail(
                "Migration verification schema contains unversioned tables; "
                "refusing to alter it"
            )

        query = dict(test_url.query)
        query["options"] = f"-csearch_path={MIGRATION_TEST_SCHEMA},public"
        migration_url = test_url.set(query=query)

        original_database_url = settings.DATABASE_URL
        try:
            # env.py reads application settings; point it only at the verified
            # isolated test database and test-only schema for this invocation.
            settings.DATABASE_URL = migration_url.render_as_string(
                hide_password=False
            )
            alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
            command.upgrade(Config(str(alembic_ini)), "head")
        finally:
            settings.DATABASE_URL = original_database_url

        migrated_engine = create_engine(migration_url, pool_pre_ping=True)
        try:
            yield migrated_engine, MIGRATION_TEST_SCHEMA
        finally:
            migrated_engine.dispose()
    finally:
        test_engine.dispose()


def test_alembic_head_builds_expected_tables_indexes_and_constraints(migrated_schema):
    engine, schema = migrated_schema
    inspector = inspect(engine)

    assert {
        "users",
        "auth_sessions",
        "ai_usage",
        "ai_quota_reservations",
        "login_rate_limits",
        "alembic_version",
    }.issubset(set(inspector.get_table_names(schema=schema)))

    with engine.connect() as connection:
        revision = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
    assert revision == "c93a7e5b41d2"

    indexes = {
        table: {item["name"] for item in inspector.get_indexes(table, schema=schema)}
        for table in (
            "users",
            "auth_sessions",
            "ai_quota_reservations",
            "login_rate_limits",
        )
    }
    assert "ix_users_email" in indexes["users"]
    assert "uq_users_single_account" in indexes["users"]
    assert "ix_auth_sessions_user_id" in indexes["auth_sessions"]
    assert "ix_ai_quota_reservations_provider_model_created_at" in indexes[
        "ai_quota_reservations"
    ]
    assert "ix_login_rate_limits_updated_at" in indexes["login_rate_limits"]
    assert "ix_login_rate_limits_window_started_at_id" in indexes[
        "login_rate_limits"
    ]

    assert any(
        item["column_names"] == ["username"]
        for item in inspector.get_unique_constraints("users", schema=schema)
    )
    assert any(
        item["column_names"] == ["token_hash"]
        for item in inspector.get_unique_constraints("auth_sessions", schema=schema)
    )
    assert any(
        item["name"] == "uq_login_rate_limits_scope_key"
        and item["column_names"] == ["scope", "key_hash"]
        for item in inspector.get_unique_constraints(
            "login_rate_limits", schema=schema
        )
    )

    session_foreign_keys = inspector.get_foreign_keys(
        "auth_sessions", schema=schema
    )
    assert any(
        item["constrained_columns"] == ["user_id"]
        and item["referred_table"] == "users"
        and item["referred_columns"] == ["id"]
        and item["options"].get("ondelete") == "CASCADE"
        for item in session_foreign_keys
    )

    for table in ("ai_quota_reservations", "ai_usage", "login_rate_limits"):
        database_checks = {
            item["name"]: _normalize_sql(item["sqltext"])
            for item in inspector.get_check_constraints(table, schema=schema)
        }
        metadata_checks = {
            constraint.name: _normalize_sql(str(constraint.sqltext))
            for constraint in Base.metadata.tables[table].constraints
            if isinstance(constraint, CheckConstraint)
        }
        assert database_checks == metadata_checks
