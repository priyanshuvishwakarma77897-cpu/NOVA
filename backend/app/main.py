
import logging
import ipaddress
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from backend.app.core.exceptions import AppException
from backend.app.core.exception_handlers import (
    app_exception_handler,
    general_exception_handler,
)
from backend.app.core.config import settings
from backend.app.core.logging import initialize_logging
from backend.app.core.request_monitoring import RequestMonitoringMiddleware
from backend.app.database.connection import engine
from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.auth import router as auth_router

logger = logging.getLogger(__name__)

initialize_logging(settings.LOG_LEVEL)


class DatabaseStartupError(RuntimeError):
    """Raised when the configured database cannot be reached at startup."""

    def __init__(self, exception_type: str):
        self.exception_type = exception_type
        super().__init__("Configured PostgreSQL is unavailable; startup aborted.")


def verify_database_connectivity(connectable=engine) -> None:
    """Verify PostgreSQL with a read-only query and a bounded connection."""
    try:
        with connectable.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise DatabaseStartupError(type(exc).__name__) from None


class ConfiguredHostPortMiddleware:
    """Enforce ports for host entries that explicitly configure a port."""

    def __init__(self, app, *, port_restrictions: dict[str, set[int]], unrestricted_hosts: set[str]):
        self.app = app
        self.port_restrictions = port_restrictions
        self.unrestricted_hosts = unrestricted_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        host_headers = [
            value.decode("latin-1")
            for name, value in scope.get("headers", [])
            if name.lower() == b"host"
        ]
        if len(host_headers) != 1:
            response = PlainTextResponse("Invalid host", status_code=400)
            await response(scope, receive, send)
            return

        try:
            parsed = urlsplit(f"//{host_headers[0]}")
            hostname = parsed.hostname
            port = parsed.port
        except ValueError:
            response = PlainTextResponse("Invalid host", status_code=400)
            await response(scope, receive, send)
            return

        if (
            not hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.netloc.endswith(":")
        ):
            response = PlainTextResponse("Invalid host", status_code=400)
            await response(scope, receive, send)
            return

        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            normalized_host = hostname.lower()
        else:
            normalized_host = str(address)

        restrictions = self.port_restrictions.get(normalized_host)
        if (
            restrictions
            and normalized_host not in self.unrestricted_hosts
            and port not in restrictions
        ):
            response = PlainTextResponse("Invalid host", status_code=400)
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def configure_http_middleware(app: FastAPI, config=settings) -> None:
    """Apply the configured host and origin boundaries to an application."""
    allowed_hosts = []
    port_restrictions: dict[str, set[int]] = {}
    unrestricted_hosts: set[str] = set()
    for entry in config.ALLOWED_HOSTS:
        if entry.startswith("["):
            closing = entry.index("]")
            host = entry[1:closing]
            port_text = (
                entry[closing + 2 :]
                if entry[closing + 1 : closing + 2] == ":"
                else ""
            )
        elif entry.count(":") > 1:
            host = entry
            port_text = ""
        elif entry.count(":") == 1:
            host, port_text = entry.rsplit(":", 1)
        else:
            host = entry
            port_text = ""
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            normalized_host = host.lower()
        else:
            # Starlette keeps IPv6 brackets in parsed Host values.
            normalized_host = str(address)
        allowed_hosts.append(
            f"[{normalized_host}]"
            if ":" in normalized_host
            else normalized_host
        )
        if port_text:
            port_restrictions.setdefault(normalized_host, set()).add(
                int(port_text)
            )
        else:
            unrestricted_hosts.add(normalized_host)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.CORS_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts,
        www_redirect=False,
    )
    app.add_middleware(
        ConfiguredHostPortMiddleware,
        port_restrictions=port_restrictions,
        unrestricted_hosts=unrestricted_hosts,
    )
    # Keep monitoring outermost so rejected hosts and CORS requests remain
    # covered by the existing request lifecycle logging.
    app.add_middleware(RequestMonitoringMiddleware)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Log safe provider metadata and readiness state when the API server starts."""
    try:
        verify_database_connectivity()
    except DatabaseStartupError as exc:
        logger.critical(
            "Configured PostgreSQL is unavailable; startup aborted.",
            extra={
                "event": "database.startup.failed",
                "status": "unavailable",
                "exception_type": exc.exception_type,
            },
        )
        raise

    brain_available = settings.is_ai_configured()
    logger.info(
        "Configured AI provider: %s",
        settings.AI_PROVIDER,
        extra={
            "event": "application.startup",
            "provider": settings.AI_PROVIDER,
            "status": "ready" if brain_available else "degraded",
        },
    )
    if not brain_available:
        logger.warning(
            "AI provider %s is not configured; starting in degraded brain mode.",
            settings.AI_PROVIDER,
            extra={
                "event": "application.degraded",
                "provider": settings.AI_PROVIDER,
                "status": "degraded",
            },
        )
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    debug=settings.DEBUG,
    lifespan=lifespan,
)
configure_http_middleware(app)
app.add_exception_handler(AppException, app_exception_handler)
app.add_exception_handler(Exception, general_exception_handler)

@app.get("/health")
async def health_check():
    return {
        "status": "live",
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
    }

app.include_router(
    auth_router,
    prefix=settings.API_V1_PREFIX + "/auth",
    tags=["Authentication"],
)
app.include_router(
    health_router,
    prefix=settings.API_V1_PREFIX + "/health",
    tags=["Health"],
)
