import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.core.logging import (
    StructuredFormatter,
    is_valid_request_id,
    request_id_context,
)
from backend.app.core.request_monitoring import RequestMonitoringMiddleware
from backend.app.main import app


def _scope(request_id_headers=(), *, path="/health", method="GET", route_path="/health"):
    headers = [(b"x-request-id", value) for value in request_id_headers]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"token=query-secret",
        "root_path": "",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "route": SimpleNamespace(path=route_path) if route_path else None,
    }


async def _invoke(middleware, scope):
    messages = []
    request_sent = False

    async def receive():
        nonlocal request_sent
        if request_sent:
            return {"type": "http.disconnect"}
        request_sent = True
        return {"type": "http.request", "body": b"body-secret", "more_body": False}

    async def send(message):
        messages.append(message)

    await middleware(scope, receive, send)
    response_start = next(item for item in messages if item["type"] == "http.response.start")
    return messages, response_start


def _header(response_start, name):
    return next(value for key, value in response_start["headers"] if key.lower() == name.lower())


def test_request_id_generated_when_missing_and_returned():
    async def endpoint(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    messages, response = asyncio.run(
        _invoke(RequestMonitoringMiddleware(endpoint), _scope())
    )
    request_id = _header(response, b"x-request-id").decode("ascii")

    assert is_valid_request_id(request_id)
    assert response["status"] == 200
    assert messages[-1]["body"] == b"ok"
    assert request_id_context.get() is None


def test_fastapi_success_and_http_error_responses_include_request_id():
    with TestClient(app, base_url="http://localhost") as client:
        success = client.get("/health")
        not_found = client.get("/path-that-does-not-exist?secret=query")

    assert success.status_code == 200
    assert is_valid_request_id(success.headers["x-request-id"])
    assert not_found.status_code == 404
    assert is_valid_request_id(not_found.headers["x-request-id"])


@pytest.mark.parametrize(
    "request_id",
    [b"0123456789abcdef0123456789abcdef", b"12345678-1234-5678-9abc-123456789abc"],
)
def test_valid_incoming_request_id_is_propagated(request_id):
    async def endpoint(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    _, response = asyncio.run(
        _invoke(RequestMonitoringMiddleware(endpoint), _scope([request_id]))
    )
    assert _header(response, b"x-request-id") == request_id.lower()


@pytest.mark.parametrize(
    "request_id", [b"bad value", b"evil\r\nX-Forged: yes", b"a" * 100]
)
def test_invalid_incoming_request_id_is_replaced(request_id):
    async def endpoint(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    _, response = asyncio.run(
        _invoke(RequestMonitoringMiddleware(endpoint), _scope([request_id]))
    )
    returned = _header(response, b"x-request-id").decode("ascii")
    assert is_valid_request_id(returned)
    assert returned != request_id.decode("ascii", errors="ignore")


def test_request_completion_log_has_safe_structured_http_metadata(caplog):
    app_logger = logging.getLogger("backend.app.tests.request_monitoring")
    caplog.set_level(logging.INFO, logger=app_logger.name)

    async def endpoint(_scope, _receive, send):
        app_logger.info("inside request")
        await send({"type": "http.response.start", "status": 418, "headers": []})
        await send({"type": "http.response.body", "body": b"body-secret"})

    asyncio.run(
        _invoke(
            RequestMonitoringMiddleware(endpoint),
            _scope([b"12345678-1234-5678-9abc-123456789abc"], path="/user/alice"),
        )
    )
    request_id = "12345678-1234-5678-9abc-123456789abc"
    records = [record for record in caplog.records if record.name == app_logger.name]
    assert records[0].request_id == request_id

    completion = next(item for item in caplog.records if getattr(item, "event", None) == "http.request.completed")
    formatted = json.loads(StructuredFormatter().format(completion))
    assert formatted["metadata"]["request_id"] == request_id
    assert formatted["metadata"]["method"] == "GET"
    assert formatted["metadata"]["path"] == "/health"
    assert formatted["metadata"]["status_code"] == 418
    assert formatted["metadata"]["duration_ms"] >= 0
    assert "query-secret" not in json.dumps(formatted)
    assert "body-secret" not in json.dumps(formatted)
    assert "alice" not in json.dumps(formatted)


def test_unhandled_exception_is_safely_logged_and_returns_generic_500(caplog):
    caplog.set_level(logging.INFO, logger="backend.app.core.request_monitoring")

    async def endpoint(_scope, _receive, _send):
        raise RuntimeError("password=hidden api_key=secret")

    messages, response = asyncio.run(
        _invoke(RequestMonitoringMiddleware(endpoint), _scope())
    )
    assert response["status"] == 500
    body = next(item["body"] for item in messages if item["type"] == "http.response.body")
    assert b"password=hidden" not in body
    assert b"api_key=secret" not in body
    failed = next(item for item in caplog.records if getattr(item, "event", None) == "http.request.failed")
    assert failed.exception_type == "RuntimeError"
    assert "password=hidden" not in failed.getMessage()
    assert "api_key=secret" not in failed.getMessage()
    assert request_id_context.get() is None


def test_http_error_response_is_completed_without_exception_log(caplog):
    caplog.set_level(logging.INFO, logger="backend.app.core.request_monitoring")

    async def endpoint(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"not found"})

    asyncio.run(_invoke(RequestMonitoringMiddleware(endpoint), _scope(route_path=None)))
    assert any(getattr(item, "event", None) == "http.request.completed" for item in caplog.records)
    assert not any(getattr(item, "event", None) == "http.request.failed" for item in caplog.records)


def test_concurrent_requests_keep_ids_isolated(caplog):
    app_logger = logging.getLogger("backend.app.tests.concurrent")
    caplog.set_level(logging.INFO, logger=app_logger.name)

    async def endpoint(_scope, _receive, send):
        before = request_id_context.get()
        await asyncio.sleep(0)
        after = request_id_context.get()
        app_logger.info("concurrent request")
        assert before == after
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def run_both():
        middleware = RequestMonitoringMiddleware(endpoint)
        await asyncio.gather(
            _invoke(middleware, _scope([b"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"])),
            _invoke(middleware, _scope([b"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"])),
        )

    asyncio.run(run_both())
    records = [record for record in caplog.records if record.name == app_logger.name]
    assert {record.request_id for record in records} == {
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    }
    assert request_id_context.get() is None
