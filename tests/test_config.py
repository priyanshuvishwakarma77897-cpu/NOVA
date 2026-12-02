import asyncio
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from backend.app.core.config import Settings, is_ai_configured, settings
from backend.app.database import connection as db_connection
from backend.app.main import (
    DatabaseStartupError,
    app,
    configure_http_middleware,
    lifespan,
    verify_database_connectivity,
)


VALID_HASH_KEY = "k9P3xL8mQ2vR7wZ4nB6tY1cF5hJ0dS9aE"
VALID_DB_URL = "postgresql+psycopg://nova_user:sTr0ng_Db_P4ss_91@localhost:5432/nova_db"


@pytest.fixture
def isolated_env(monkeypatch):
    for var in (
        "ENVIRONMENT",
        "DEBUG",
        "LOG_LEVEL",
        "AI_PROVIDER",
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "AUTH_RATE_LIMIT_HASH_KEY",
        "DATABASE_URL",
        "DATABASE_CONNECT_TIMEOUT_SECONDS",
        "GROQ_TIMEOUT_SECONDS",
        "GEMINI_TIMEOUT_SECONDS",
        "TRUSTED_PROXIES",
        "CORS_ORIGINS",
        "ALLOWED_HOSTS",
        "SECURE_COOKIES",
    ):
        monkeypatch.delenv(var, raising=False)


def _make_settings(**overrides) -> Settings:
    params = {
        "_env_file": None,
        "AUTH_RATE_LIMIT_HASH_KEY": VALID_HASH_KEY,
        "DATABASE_URL": VALID_DB_URL,
    }
    params.update(overrides)
    return Settings(**params)


def test_valid_development_settings_without_ai_keys(isolated_env):
    cfg = _make_settings()

    assert cfg.ENVIRONMENT == "development"
    assert cfg.TRUSTED_PROXIES == []
    assert cfg.CORS_ORIGINS == []
    assert cfg.ALLOWED_HOSTS == ["localhost", "127.0.0.1"]
    assert cfg.SECURE_COOKIES is False
    assert cfg.is_ai_configured() is False
    assert is_ai_configured(cfg) is False
    assert cfg.DATABASE_CONNECT_TIMEOUT_SECONDS == 5
    assert cfg.GROQ_TIMEOUT_SECONDS == 60
    assert cfg.GEMINI_TIMEOUT_SECONDS == 90


@pytest.mark.parametrize(
    ("name", "timeout"),
    [
        ("GROQ_TIMEOUT_SECONDS", 0),
        ("GROQ_TIMEOUT_SECONDS", 301),
        ("GEMINI_TIMEOUT_SECONDS", 0),
        ("GEMINI_TIMEOUT_SECONDS", 301),
    ],
)
def test_provider_timeouts_are_bounded(isolated_env, name, timeout):
    with pytest.raises(ValidationError):
        _make_settings(**{name: timeout})


@pytest.mark.parametrize("timeout", [0, -1, 31])
def test_database_connect_timeout_is_bounded(isolated_env, timeout):
    with pytest.raises(ValidationError):
        _make_settings(DATABASE_CONNECT_TIMEOUT_SECONDS=timeout)


def test_database_connect_timeout_is_passed_to_postgresql_engine(monkeypatch):
    calls = {}
    sentinel_engine = object()

    def fake_create_engine(url, **kwargs):
        calls["url"] = url
        calls["kwargs"] = kwargs
        return sentinel_engine

    monkeypatch.setattr(db_connection, "create_engine", fake_create_engine)
    engine = db_connection.create_database_engine(VALID_DB_URL, 7)

    assert engine is sentinel_engine
    assert calls["url"] == VALID_DB_URL
    assert calls["kwargs"]["connect_args"] == {"connect_timeout": 7}
    assert calls["kwargs"]["pool_pre_ping"] is True


def test_database_startup_probe_runs_read_only_query():
    class FakeConnection:
        def __init__(self):
            self.query = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query):
            self.query = str(query)

    class FakeEngine:
        def __init__(self):
            self.connection = FakeConnection()

        def connect(self):
            return self.connection

    fake_engine = FakeEngine()
    verify_database_connectivity(fake_engine)

    assert fake_engine.connection.query == "SELECT 1"


def test_database_startup_probe_raises_sanitized_failure():
    class FakeEngine:
        def connect(self):
            raise OperationalError("connect", {}, Exception("password=secret"))

    with pytest.raises(DatabaseStartupError) as error:
        verify_database_connectivity(FakeEngine())

    assert error.value.exception_type == "OperationalError"
    assert "password=secret" not in str(error.value)


def test_startup_aborts_and_logs_only_safe_database_error(caplog, monkeypatch):
    import backend.app.main as main_module

    monkeypatch.setattr(
        main_module,
        "verify_database_connectivity",
        lambda: (_ for _ in ()).throw(DatabaseStartupError("OperationalError")),
    )

    async def start_app():
        async with lifespan(app):
            pass

    with pytest.raises(DatabaseStartupError):
        asyncio.run(start_app())

    assert "password" not in caplog.text.lower()
    assert "secret" not in caplog.text.lower()


@pytest.mark.parametrize(
    "bad_key",
    [
        "short_key",
        " " * 32,
        f" {VALID_HASH_KEY}",
        f"{VALID_HASH_KEY[:16]} {VALID_HASH_KEY[16:]}",
        "a" * 32,
        "abababababababababababababababab",
        "1234567890" * 4,
        "1234567890" * 3 + "12",
        "aB1cD2eF3g" * 4,
        "0123456789abcdef0123456789abcdef",
        "zyxwvutsrqponmlk9P3xL8mQ2vR7wZ4n",
        "qwertyuiopasdfghjklzxcvbnm123456",
        "changeme_0123456789abcdef01234567",
        "your_secret_key_for_nova_0123456789",
        "placeholder_hash_key_0123456789ab",
    ],
)
def test_rejects_weak_whitespace_or_placeholder_hash_key(isolated_env, bad_key):
    with pytest.raises(ValidationError):
        _make_settings(AUTH_RATE_LIMIT_HASH_KEY=bad_key)


@pytest.mark.parametrize(
    "bad_url",
    [
        "sqlite:///./nova.db",
        "mysql+pymysql://user:sTr0ng_Db_P4ss_91@localhost:3306/nova",
        "postgres://user:sTr0ng_Db_P4ss_91@localhost:5432/nova",
        "not a url",
        f" {VALID_DB_URL}",
        "postgresql+psycopg://nova_user:sTr0ng_Db_P4ss_91@localhost:5432/",
        "postgresql+psycopg://nova_user:@localhost:5432/nova_db",
        "postgresql+psycopg://nova_user:   @localhost:5432/nova_db",
        "postgresql+psycopg://assistant_app:your_password@localhost:5432/personal_assistant_db",
        "postgresql+psycopg://assistant_app:replace_with_a_real_password@localhost:5432/nova_db",
        "postgresql+psycopg://assistant_app:changeme@localhost:5432/personal_assistant_db",
        "postgresql+psycopg://assistant_app:password@localhost:5432/personal_assistant_db",
    ],
)
def test_rejects_invalid_scheme_or_placeholder_database_url(isolated_env, bad_url):
    with pytest.raises(ValidationError):
        _make_settings(DATABASE_URL=bad_url)


def test_accepts_list_and_env_encoded_proxy_cors_and_host_settings(
    isolated_env, monkeypatch
):
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1, ::1, 100.64.0.0/10")
    monkeypatch.setenv(
        "CORS_ORIGINS", '["https://nova.tailnet.ts.net", "http://[::1]:8000"]'
    )
    monkeypatch.setenv(
        "ALLOWED_HOSTS", "localhost,nova.tailnet.ts.net:8443,[::1]:8000"
    )
    monkeypatch.setenv("SECURE_COOKIES", "true")

    cfg = _make_settings()

    assert cfg.TRUSTED_PROXIES == ["127.0.0.1", "::1", "100.64.0.0/10"]
    assert cfg.CORS_ORIGINS == ["https://nova.tailnet.ts.net", "http://[::1]:8000"]
    assert cfg.ALLOWED_HOSTS == ["localhost", "nova.tailnet.ts.net:8443", "[::1]:8000"]
    assert cfg.SECURE_COOKIES is True


def test_http_middleware_enforces_configured_host_and_exact_cors_origin():
    cfg = _make_settings(
        ALLOWED_HOSTS=["nova.local:8000", "[::1]:8000"],
        CORS_ORIGINS=["https://ui.nova.local"],
    )
    secured_app = FastAPI()
    configure_http_middleware(secured_app, cfg)

    @secured_app.get("/")
    async def root():
        return {"ok": True}

    with TestClient(secured_app, base_url="http://nova.local:8000") as client:
        allowed = client.get("/", headers={"Origin": "https://ui.nova.local"})
        rejected_origin = client.options(
            "/",
            headers={
                "Origin": "https://unconfigured.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        rejected_host = client.get("/", headers={"Host": "unconfigured.example"})
        rejected_port = client.get("/", headers={"Host": "nova.local:8001"})
        allowed_ipv6_port = client.get("/", headers={"Host": "[::1]:8000"})
        rejected_ipv6_port = client.get("/", headers={"Host": "[::1]:8001"})

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "https://ui.nova.local"
    assert "access-control-allow-credentials" not in allowed.headers
    assert rejected_origin.status_code == 400
    assert "access-control-allow-origin" not in rejected_origin.headers
    assert rejected_host.status_code == 400
    assert rejected_port.status_code == 400
    assert allowed_ipv6_port.status_code == 200
    assert rejected_ipv6_port.status_code == 400


def test_host_only_allowlist_entry_accepts_any_port_for_that_hostname():
    cfg = _make_settings(ALLOWED_HOSTS=["localhost"], CORS_ORIGINS=[])
    secured_app = FastAPI()
    configure_http_middleware(secured_app, cfg)

    @secured_app.get("/")
    async def root():
        return {"ok": True}

    with TestClient(secured_app, base_url="http://localhost:8010") as client:
        response = client.get("/")

    assert response.status_code == 200


def test_http_middleware_keeps_cors_disabled_when_origin_list_is_empty():
    cfg = _make_settings(ALLOWED_HOSTS=["localhost"], CORS_ORIGINS=[])
    secured_app = FastAPI()
    configure_http_middleware(secured_app, cfg)

    @secured_app.get("/")
    async def root():
        return {"ok": True}

    with TestClient(secured_app, base_url="http://localhost") as client:
        response = client.get("/", headers={"Origin": "https://ui.nova.local"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("TRUSTED_PROXIES", ["*"]),
        ("TRUSTED_PROXIES", ["not-an-ip"]),
        ("CORS_ORIGINS", ["*"]),
        ("CORS_ORIGINS", ["https://nova.tailnet.ts.net/"]),
        ("CORS_ORIGINS", ["https://nova.tailnet.ts.net:"]),
        ("CORS_ORIGINS", ["https://nova.tailnet.ts.net:0"]),
        ("CORS_ORIGINS", ["https://nova.tailnet.ts.net:65536"]),
        ("CORS_ORIGINS", ["https://nova.tailnet.ts.net:abc"]),
        ("CORS_ORIGINS", ["ftp://nova.tailnet.ts.net"]),
        ("ALLOWED_HOSTS", ["*"]),
        ("ALLOWED_HOSTS", ["*.tailnet.ts.net"]),
        ("ALLOWED_HOSTS", ["https://nova.tailnet.ts.net"]),
        ("ALLOWED_HOSTS", ["bad host"]),
        ("ALLOWED_HOSTS", ["user@localhost"]),
        ("ALLOWED_HOSTS", ["bad$host.local"]),
        ("ALLOWED_HOSTS", ["localhost:99999"]),
        ("ALLOWED_HOSTS", ["localhost:abc"]),
        ("ALLOWED_HOSTS", ["[::1]:0"]),
        ("ALLOWED_HOSTS", ["-invalid.example"]),
    ],
)
def test_rejects_invalid_proxy_cors_and_host_values(isolated_env, field, value):
    with pytest.raises(ValidationError):
        _make_settings(**{field: value})


def test_production_rules_enforce_hardened_settings(isolated_env):
    valid_prod = _make_settings(
        ENVIRONMENT="production",
        DEBUG=False,
        SECURE_COOKIES=True,
        ALLOWED_HOSTS=["nova.tailnet.ts.net"],
        CORS_ORIGINS=["https://nova.tailnet.ts.net"],
        TRUSTED_PROXIES=["127.0.0.1"],
    )
    assert valid_prod.ENVIRONMENT == "production"
    assert valid_prod.is_ai_configured() is False

    with pytest.raises(ValidationError, match="DEBUG"):
        _make_settings(ENVIRONMENT="production", DEBUG=True, SECURE_COOKIES=True)

    with pytest.raises(ValidationError, match="SECURE_COOKIES"):
        _make_settings(ENVIRONMENT="production", DEBUG=False, SECURE_COOKIES=False)

    with pytest.raises(ValidationError, match="ALLOWED_HOSTS"):
        _make_settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECURE_COOKIES=True,
            ALLOWED_HOSTS=[],
        )

    with pytest.raises(ValidationError, match="password"):
        _make_settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECURE_COOKIES=True,
            DATABASE_URL="postgresql+psycopg://nova_user@localhost:5432/nova_db",
        )

    with pytest.raises(ValidationError, match="placeholder"):
        _make_settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECURE_COOKIES=True,
            DATABASE_URL=(
                "postgresql+psycopg://assistant_app:"
                "replace_with_a_real_password@localhost:5432/nova_db"
            ),
        )

    with pytest.raises(ValidationError, match="https://"):
        _make_settings(
            ENVIRONMENT="production",
            DEBUG=False,
            SECURE_COOKIES=True,
            CORS_ORIGINS=["http://nova.tailnet.ts.net"],
        )


@pytest.mark.parametrize(
    ("provider", "groq_key", "gemini_key", "expected"),
    [
        ("groq", "", "gemini-key", False),
        ("groq", "   ", "gemini-key", False),
        ("groq", "groq-key", "", True),
        ("gemini", "groq-key", "", False),
        ("gemini", "groq-key", "   ", False),
        ("gemini", "", "gemini-key", True),
    ],
)
def test_degraded_mode_detection(
    isolated_env, provider, groq_key, gemini_key, expected
):
    cfg = _make_settings(
        AI_PROVIDER=provider,
        GROQ_API_KEY=groq_key,
        GEMINI_API_KEY=gemini_key,
    )
    assert cfg.is_ai_configured() is expected
    assert is_ai_configured(cfg) is expected


def test_health_liveness_remains_healthy_without_ai_credentials(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")

    with TestClient(app, base_url="http://localhost") as client:
        live = client.get("/health")

    assert live.status_code == 200
    assert live.json() == {
        "status": "live",
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
    }

    secret_key = "gsk_test_secret_must_never_leak"
    monkeypatch.setattr(settings, "GROQ_API_KEY", secret_key)
    with TestClient(app, base_url="http://localhost") as client:
        still_live = client.get("/health")

    assert still_live.status_code == 200
    assert still_live.json()["status"] == "live"
    assert secret_key not in still_live.text


def test_startup_logs_warning_only_in_degraded_mode(monkeypatch, caplog):
    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    caplog.set_level(logging.INFO, logger="backend.app.main")

    async def start_and_stop():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(start_and_stop())
    warnings = [
        record
        for record in caplog.records
        if record.name == "backend.app.main" and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].event == "application.degraded"
    assert warnings[0].provider == "groq"
    assert warnings[0].status == "degraded"

    caplog.clear()
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_configured_key")
    asyncio.run(start_and_stop())
    warnings_when_ready = [
        record
        for record in caplog.records
        if record.name == "backend.app.main" and record.levelno == logging.WARNING
    ]
    assert warnings_when_ready == []
