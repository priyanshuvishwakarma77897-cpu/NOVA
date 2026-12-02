from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.api.routes import auth as auth_routes
from backend.app.core import dependencies
from backend.app.core.config import settings
from backend.app.database.session import get_db
from backend.app.main import app


def _fake_request(peer_host: str | None, forwarded_for: str | None = None):
    headers = {}
    if forwarded_for is not None:
        headers["x-forwarded-for"] = forwarded_for
    client = SimpleNamespace(host=peer_host) if peer_host is not None else None
    return SimpleNamespace(client=client, headers=headers)


def test_resolve_client_ip_ignores_forwarded_for_for_untrusted_peer(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1"])
    req = _fake_request("192.168.1.50", "203.0.113.99")
    assert auth_routes._resolve_client_ip(req) == "192.168.1.50"


def test_resolve_client_ip_uses_forwarded_for_for_trusted_exact_and_cidr(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1", "100.64.0.0/10"])

    assert (
        auth_routes._resolve_client_ip(_fake_request("127.0.0.1", "203.0.113.99"))
        == "203.0.113.99"
    )
    assert (
        auth_routes._resolve_client_ip(_fake_request("100.64.12.34", "198.51.100.7"))
        == "198.51.100.7"
    )
    assert (
        auth_routes._resolve_client_ip(
            _fake_request("::ffff:127.0.0.1", "203.0.113.10")
        )
        == "203.0.113.10"
    )


def test_resolve_client_ip_walks_right_to_left_skipping_trusted_proxies(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1", "10.0.0.0/8"])
    req = _fake_request("127.0.0.1", "1.2.3.4, 203.0.113.50, 10.0.0.5")
    assert auth_routes._resolve_client_ip(req) == "203.0.113.50"


@pytest.mark.parametrize("forwarded_for", ["not-an-ip", "203.0.113.7,not-an-ip"])
def test_resolve_client_ip_falls_back_for_malformed_forwarded_chain(
    monkeypatch, forwarded_for
):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1"])
    req = _fake_request("127.0.0.1", forwarded_for)
    assert auth_routes._resolve_client_ip(req) == "127.0.0.1"


@pytest.mark.parametrize("forwarded_for", [",", " , , "])
def test_resolve_client_ip_falls_back_for_empty_forwarded_chain(
    monkeypatch, forwarded_for
):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1"])
    req = _fake_request("127.0.0.1", forwarded_for)
    assert auth_routes._resolve_client_ip(req) == "127.0.0.1"


def test_resolve_client_ip_falls_back_when_every_forwarded_hop_is_trusted(
    monkeypatch,
):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", ["127.0.0.1", "10.0.0.0/8"])
    req = _fake_request("127.0.0.1", "10.0.0.8, 10.0.0.9")
    assert auth_routes._resolve_client_ip(req) == "127.0.0.1"


class _TrackingSession:
    def __init__(self):
        self.rolled_back = False
        self.committed = False
        self.closed = False

    def rollback(self):
        self.rolled_back = True

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


def test_logout_rolls_back_and_returns_503_on_database_error(monkeypatch):
    session = _TrackingSession()

    def override_get_db():
        yield session

    def fail_revoke(_db, _token):
        raise OperationalError("UPDATE", {}, Exception("sensitive db detail"))

    monkeypatch.setattr(auth_routes, "revoke_session", fail_revoke)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.post(
                "/api/v1/auth/logout",
                headers={"Authorization": "Bearer test-token"},
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json()["detail"] == "Authentication service temporarily unavailable."
    assert "sensitive db detail" not in response.text
    assert session.rolled_back is True
    assert session.committed is False


def test_logout_rolls_back_when_session_is_invalid(monkeypatch):
    session = _TrackingSession()

    def override_get_db():
        yield session

    monkeypatch.setattr(auth_routes, "revoke_session", lambda _db, _token: False)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.post(
                "/api/v1/auth/logout",
                headers={"Authorization": "Bearer test-token"},
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert session.rolled_back is True
    assert session.committed is False


def test_get_current_user_rolls_back_and_returns_503_on_database_error(monkeypatch):
    session = _TrackingSession()

    def override_get_db():
        yield session

    def fail_lookup(_db, _token):
        raise OperationalError("SELECT", {}, Exception("sensitive db detail"))

    monkeypatch.setattr(dependencies, "get_active_session", fail_lookup)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": "Bearer test-token"},
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json()["detail"] == "Authentication service temporarily unavailable."
    assert "sensitive db detail" not in response.text
    assert session.rolled_back is True
    assert session.committed is False
