"""Request correlation and privacy-safe HTTP lifecycle logging."""

import logging
import time
import uuid

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.core.exception_handlers import general_exception_handler
from backend.app.core.logging import is_valid_request_id, request_id_context


logger = logging.getLogger(__name__)
_REQUEST_ID_HEADER = b"x-request-id"
_RESPONSE_REQUEST_ID_HEADER = b"X-Request-ID"


def _request_id_from_headers(headers: list[tuple[bytes, bytes]]) -> str:
    values = [
        value for name, value in headers if name.lower() == _REQUEST_ID_HEADER
    ]
    if len(values) == 1:
        try:
            candidate = values[0].decode("ascii")
        except UnicodeDecodeError:
            candidate = ""
        if is_valid_request_id(candidate):
            return candidate.lower()
    return uuid.uuid4().hex


def _safe_method(scope: Scope) -> str:
    method = scope.get("method", "")
    if (
        isinstance(method, str)
        and method.isascii()
        and method.isalpha()
        and len(method) <= 16
    ):
        return method.upper()
    return "UNKNOWN"


def _safe_route_path(scope: Scope) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path.startswith("/"):
        return route_path
    return "<unmatched>"


class RequestMonitoringMiddleware:
    """Correlate each HTTP request and log body-free lifecycle events."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _request_id_from_headers(scope.get("headers", []))
        token = request_id_context.set(request_id)
        started = time.perf_counter()
        status_code = 500
        response_started = False
        method = _safe_method(scope)

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != _REQUEST_ID_HEADER
                ]
                headers.append(
                    (_RESPONSE_REQUEST_ID_HEADER.lower(), request_id.encode("ascii"))
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception as exc:
                path = _safe_route_path(scope)
                logger.error(
                    "Unexpected HTTP request failure",
                    extra={
                        "event": "http.request.failed",
                        "request_id": request_id,
                        "method": method,
                        "path": path,
                        "status_code": status_code,
                        "exception_type": type(exc).__name__,
                    },
                )
                if not response_started:
                    response = await general_exception_handler(
                        Request(scope, receive=receive), exc
                    )
                    await response(scope, receive, send_with_request_id)
                    status_code = 500
        finally:
            path = _safe_route_path(scope)
            duration_ms = max(0.0, (time.perf_counter() - started) * 1000)
            logger.info(
                "HTTP request completed",
                extra={
                    "event": "http.request.completed",
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": round(duration_ms, 3),
                },
            )
            request_id_context.reset(token)
