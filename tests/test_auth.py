from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from backend.app.core.config import settings
from backend.app.api.routes import auth as auth_routes
from backend.app.main import app
from backend.app.models import AuthSession, LoginRateLimit, User
from backend.app.services.auth.login_rate_limiter import _get_buckets
from backend.app.services.auth.login_rate_limit_maintenance import (
    cleanup_expired_login_rate_limits,
)
import backend.app.services.auth.login_rate_limiter as limiter


def setup_owner(client):
    return client.post(
        "/api/v1/auth/setup",
        json={
            "username": "owner",
            "email": "owner@example.com",
            "password": "correct horse battery staple",
        },
    )


def login(client, username="owner", password="correct horse battery staple", **headers):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=headers,
    )


def test_initial_account_creation(client, session_factory):
    response = setup_owner(client)
    assert response.status_code == 201
    assert response.json()["user"]["username"] == "owner"
    assert setup_owner(client).status_code == 409
    with session_factory() as db:
        user = db.scalar(select(User).where(User.username == "owner"))
        assert user is not None
        assert user.password_hash != "correct horse battery staple"


def test_successful_login_and_profile(client):
    setup_owner(client)
    response = login(client)
    assert response.status_code == 200
    token = response.json()["access_token"]
    profile = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert profile.status_code == 200
    assert profile.json()["username"] == "owner"


def test_invalid_credentials_are_generic_for_unknown_and_known_users(client):
    setup_owner(client)
    known = login(client, password="incorrect password value")
    unknown = login(client, username="missing", password="incorrect password value")
    assert known.status_code == unknown.status_code == 401
    assert known.json()["detail"] == unknown.json()["detail"] == "Invalid username or password."


def test_first_failures_persist_and_increment_both_buckets(client, session_factory):
    setup_owner(client)

    for expected_count in (1, 2):
        response = login(client, password="incorrect password value")
        assert response.status_code == 401
        with session_factory() as db:
            records = list(db.scalars(select(LoginRateLimit)))
            assert {record.scope: record.failure_count for record in records} == {
                "username_ip": expected_count,
                "ip": expected_count,
            }


def test_missing_authentication_token(client):
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_session_revocation(client, session_factory):
    setup_owner(client)
    token = login(client).json()["access_token"]
    assert client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    with session_factory() as db:
        assert db.scalar(select(AuthSession)).revoked_at is not None


def test_username_ip_limit_and_retry_after(client, session_factory, monkeypatch):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_USER_IP_MAX_ATTEMPTS", 5)
    current_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(limiter, "_now", lambda: current_time)
    for _ in range(5):
        assert login(client, password="incorrect password value").status_code == 401
    limited = login(client, password="incorrect password value")
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) == 900

    current_time += timedelta(seconds=2, microseconds=200_000)
    limited = login(client, password="incorrect password value")
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) == 898
    with session_factory() as db:
        identity = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip"))
        ip_bucket = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "ip"))
        assert identity.failure_count == ip_bucket.failure_count == 5


def test_ip_wide_limit(client, session_factory, monkeypatch):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_USER_IP_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "AUTH_LOGIN_IP_MAX_ATTEMPTS", 30)
    current_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(limiter, "_now", lambda: current_time)
    for attempt in range(30):
        response = login(
            client,
            username=f"guest{attempt:02d}",
            password="incorrect password value",
        )
        assert response.status_code == 401
    limited = login(client, username="guest30", password="incorrect password value")
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) == 900
    with session_factory() as db:
        ip_bucket = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "ip"))
        assert ip_bucket.failure_count == 30


def test_retry_after_uses_longest_active_bucket_window(
    client, session_factory, monkeypatch
):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_USER_IP_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "AUTH_LOGIN_IP_MAX_ATTEMPTS", 30)
    window_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(limiter, "_now", lambda: window_start)
    for _ in range(5):
        assert login(client, password="incorrect password value").status_code == 401

    with session_factory.begin() as db:
        identity = db.scalar(
            select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip")
        )
        ip_bucket = db.scalar(
            select(LoginRateLimit).where(LoginRateLimit.scope == "ip")
        )
        ip_bucket.failure_count = 30
        ip_bucket.window_started_at = window_start + timedelta(seconds=300)
        ip_bucket.blocked_until = ip_bucket.window_started_at + timedelta(seconds=900)
        identity.window_started_at = window_start

    current_time = window_start + timedelta(seconds=600)
    monkeypatch.setattr(limiter, "_now", lambda: current_time)
    response = login(client, password="incorrect password value")
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) == 600


def test_successful_authentication_resets_identity_counter(client, session_factory):
    setup_owner(client)
    login(client, password="incorrect password value")
    assert login(client).status_code == 200
    with session_factory() as db:
        assert db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip")) is None
        ip_bucket = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "ip"))
        assert ip_bucket.failure_count == 1


def test_expired_window_resets_counter(client, session_factory, monkeypatch):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_USER_IP_MAX_ATTEMPTS", 5)
    for _ in range(5):
        assert login(client, password="incorrect password value").status_code == 401
    assert login(client, password="incorrect password value").status_code == 429
    with session_factory.begin() as db:
        row = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip"))
        row.window_started_at = datetime.now(timezone.utc) - timedelta(seconds=1000)
        row.blocked_until = datetime.now(timezone.utc) - timedelta(seconds=100)
    response = login(client, password="incorrect password value")
    assert response.status_code == 401
    with session_factory() as db:
        identity = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip"))
        assert identity.failure_count == 1


def test_concurrent_failures_cannot_exceed_limit(client, monkeypatch, session_factory):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_USER_IP_MAX_ATTEMPTS", 5)

    def attempt(_):
        # Each worker owns its TestClient; the request dependency creates a
        # separate SQLAlchemy Session for every request.
        with TestClient(
            app,
            base_url="http://localhost",
            client=("127.0.0.1", 50000),
        ) as worker_client:
            return login(
                worker_client, password="incorrect password value"
            ).status_code

    with ThreadPoolExecutor(max_workers=12) as executor:
        statuses = list(executor.map(attempt, range(12)))
    assert statuses.count(401) == 5
    assert statuses.count(429) == 7
    with session_factory() as db:
        identity = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip"))
        assert identity.failure_count == 5


def test_login_transaction_rolls_back_on_session_creation_failure(client, session_factory, monkeypatch):
    setup_owner(client)
    assert login(client, password="incorrect password value").status_code == 401

    def fail_session(*args, **kwargs):
        raise OperationalError("insert", {}, Exception("simulated failure"))

    monkeypatch.setattr(auth_routes, "create_session", fail_session)
    response = login(client)
    assert response.status_code == 503
    with session_factory() as db:
        assert db.scalar(select(AuthSession)) is None
        identity = db.scalar(select(LoginRateLimit).where(LoginRateLimit.scope == "username_ip"))
        assert identity.failure_count == 1


def test_forwarded_for_header_is_not_trusted(client, monkeypatch, session_factory):
    setup_owner(client)
    monkeypatch.setattr(settings, "AUTH_LOGIN_IP_MAX_ATTEMPTS", 1)
    assert login(
        client,
        password="incorrect password value",
        **{"X-Forwarded-For": "203.0.113.99"},
    ).status_code == 401
    assert login(
        client,
        password="incorrect password value",
        **{"X-Forwarded-For": "203.0.113.99"},
    ).status_code == 429
    # The blocked bucket belongs to the actual TestClient peer (127.0.0.1).
    with session_factory() as db:
        rows = list(db.scalars(select(LoginRateLimit).where(LoginRateLimit.scope == "ip")))
        assert len(rows) == 1
        assert rows[0].key_hash == _get_buckets("owner", "127.0.0.1")[1]["key_hash"]


def test_forwarded_for_header_uses_trusted_proxy_cidr(
    client, monkeypatch, session_factory
):
    setup_owner(client)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.0/8"])
    monkeypatch.setattr(settings, "AUTH_LOGIN_IP_MAX_ATTEMPTS", 1)

    assert login(
        client,
        password="incorrect password value",
        **{"X-Forwarded-For": "198.51.100.1, 203.0.113.99"},
    ).status_code == 401
    assert login(
        client,
        password="incorrect password value",
        **{"X-Forwarded-For": "198.51.100.1, 203.0.113.99"},
    ).status_code == 429

    with session_factory() as db:
        rows = list(db.scalars(select(LoginRateLimit).where(LoginRateLimit.scope == "ip")))
        assert len(rows) == 1
        assert rows[0].key_hash == _get_buckets("owner", "203.0.113.99")[1]["key_hash"]


def _add_cleanup_rows(session_factory, starts_at):
    with session_factory.begin() as db:
        rows = [
            LoginRateLimit(
                scope="ip",
                key_hash=uuid4().hex * 2,
                window_started_at=started_at,
                failure_count=1,
                updated_at=started_at,
            )
            for started_at in starts_at
        ]
        db.add_all(rows)
        return [row.key_hash for row in rows]


def test_rate_limit_cleanup_waits_for_retention_and_preserves_active_rows(
    session_factory, monkeypatch
):
    window_seconds = settings.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    monkeypatch.setattr(limiter, "_now", lambda: now)
    total_retention = timedelta(seconds=window_seconds, hours=24)
    expired = now - total_retention - timedelta(seconds=1)
    retention_not_elapsed = now - total_retention + timedelta(seconds=1)
    active = now
    expired_key, recent_key, active_key = _add_cleanup_rows(
        session_factory, [expired, retention_not_elapsed, active]
    )

    with session_factory.begin() as db:
        assert cleanup_expired_login_rate_limits(db, now=now) == 1

    with session_factory() as db:
        remaining = set(db.scalars(select(LoginRateLimit.key_hash)))
        assert expired_key not in remaining
        assert {recent_key, active_key} <= remaining


def test_rate_limit_cleanup_respects_batch_limit(session_factory):
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    expired = now - timedelta(
        seconds=settings.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS + 24 * 60 * 60 + 1,
    )
    keys = _add_cleanup_rows(session_factory, [expired, expired, expired])

    with session_factory.begin() as db:
        assert cleanup_expired_login_rate_limits(db, batch_size=2, now=now) == 2
    with session_factory() as db:
        remaining = set(db.scalars(select(LoginRateLimit.key_hash)))
        assert len(remaining & set(keys)) == 1

    with session_factory.begin() as db:
        assert cleanup_expired_login_rate_limits(db, batch_size=2, now=now) == 1


@pytest.mark.parametrize("batch_size", [0, -1, 5_001, True])
def test_rate_limit_cleanup_rejects_unbounded_batch_sizes(session_factory, batch_size):
    with session_factory.begin() as db:
        with pytest.raises(ValueError):
            cleanup_expired_login_rate_limits(db, batch_size=batch_size)
