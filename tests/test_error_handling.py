import asyncio

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.core.dependencies import get_db
from backend.app.main import app


def test_missing_bearer_credentials_return_401_for_me_and_logout():
    with TestClient(app, base_url="http://localhost") as client:
        me = client.get("/api/v1/auth/me")
        logout = client.post("/api/v1/auth/logout")

    assert me.status_code == logout.status_code == 401
    assert me.headers["www-authenticate"] == "Bearer"
    assert logout.headers["www-authenticate"] == "Bearer"


def test_database_health_query_failure_returns_safe_503():
    internal_error = "SELECT secret FROM users at db.internal with api_key=private"

    class FailingSession:
        def execute(self, _statement):
            raise OperationalError("SELECT 1", {}, Exception(internal_error))

        def close(self):
            pass

    def override_get_db():
        yield FailingSession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get("/api/v1/health/database")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert internal_error not in response.text
    assert "Database health check is temporarily unavailable." in response.text


def test_database_health_success_response_is_unchanged():
    class HealthySession:
        def execute(self, _statement):
            return None

        def scalars(self, _statement):
            class Results:
                def all(self):
                    return []

            return Results()

        def close(self):
            pass

    def override_get_db():
        yield HealthySession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get("/api/v1/health/database")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "connected"}


def test_root_health_reports_liveness_only():
    with TestClient(app, base_url="http://localhost") as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "live"
    assert "database" not in response.json()


def test_readiness_reports_database_and_ai_configuration_separately(monkeypatch):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")

    class HealthySession:
        def execute(self, _statement):
            return None

        def scalars(self, _statement):
            class Results:
                def all(self):
                    return []

            return Results()

        def close(self):
            pass

    def override_get_db():
        yield HealthySession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get("/api/v1/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "application": "live",
        "database": "ready",
        "ai": {
            "configuration": "unconfigured",
            "local_quota": "available",
            "brain_available": False,
            "provider": "groq",
            "provider_reachability": "unknown",
        },
    }


def test_readiness_returns_safe_503_when_database_is_unavailable():
    internal_error = "db.internal user=assistant password=private"

    class FailingSession:
        def execute(self, _statement):
            raise OperationalError("SELECT 1", {}, Exception(internal_error))

        def close(self):
            pass

    def override_get_db():
        yield FailingSession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get("/api/v1/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["database"] == "unavailable"
    assert response.json()["application"] == "live"
    assert internal_error not in response.text


def test_readiness_distinguishes_quota_exhaustion_from_provider_reachability(
    monkeypatch,
):
    from backend.app.api.routes import health as health_routes
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "configured-test-key")
    monkeypatch.setattr(
        health_routes, "get_local_quota_availability", lambda *_args: "exhausted"
    )

    class HealthySession:
        def execute(self, _statement):
            return None

        def close(self):
            pass

    def override_get_db():
        yield HealthySession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, base_url="http://localhost") as client:
            response = client.get("/api/v1/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json()["ai"] == {
        "configuration": "configured",
        "local_quota": "exhausted",
        "brain_available": False,
        "provider": "groq",
        "provider_reachability": "unknown",
    }


def test_cli_does_not_display_raw_database_exception(monkeypatch, capsys, caplog):
    from backend.app import cli

    internal_error = "SELECT password FROM users at db.internal api_key=private"
    prompts = iter(["hello", "quit"])

    monkeypatch.setattr(cli, "show_header", lambda: None)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))

    async def fail_request(_prompt):
        raise OperationalError("SELECT password", {}, Exception(internal_error))

    monkeypatch.setattr(cli, "generate_ai_response", fail_request)

    assert asyncio.run(cli.main()) == 1
    output = capsys.readouterr().out
    assert "internal error" in output
    assert internal_error not in output
    assert "SELECT password" not in output
    assert "api_key=private" not in output
    assert "Unexpected CLI request failure" in caplog.text
    assert "OperationalError" in caplog.text


def test_cli_preserves_safe_orchestration_error_message(monkeypatch, capsys):
    from backend.app import cli
    from backend.app.services.ai.orchestrator import AIOrchestrationError

    prompts = iter(["hello", "quit"])
    monkeypatch.setattr(cli, "show_header", lambda: None)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))

    async def fail_request(_prompt):
        raise AIOrchestrationError("The quota reservation has been retained.")

    monkeypatch.setattr(cli, "generate_ai_response", fail_request)

    assert asyncio.run(cli.main()) == 0
    assert "The quota reservation has been retained." in capsys.readouterr().out
