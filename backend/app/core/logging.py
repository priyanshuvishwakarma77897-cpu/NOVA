"""Centralized, privacy-conscious application logging configuration."""

import json
import logging
import math
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any


_LOGGER_NAME = "backend.app"
_HANDLER_MARKER = "_nova_structured_handler"
_EVENT_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{1,80}$")
_REQUEST_ID_PATTERN = re.compile(
    r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_METHOD_PATTERN = re.compile(r"^[A-Z]{1,16}$")
_PATH_PATTERN = re.compile(r"^(?:/[A-Za-z0-9_./{}:-]{0,256}|<unmatched>)$")
_METADATA_STRING_PATTERNS = {
    "exception_type": re.compile(r"^[a-zA-Z0-9_.]{1,100}$"),
    "provider": re.compile(r"^[a-zA-Z0-9_.-]{1,40}$"),
    "model": re.compile(r"^[a-zA-Z0-9_./-]{1,100}$"),
    "operation": re.compile(r"^[a-zA-Z0-9_.-]{1,60}$"),
    "status": re.compile(r"^[a-zA-Z0-9_.-]{1,40}$"),
    "method": _METHOD_PATTERN,
    "path": _PATH_PATTERN,
}
_APPROVED_METADATA = (
    "exception_type",
    "provider",
    "model",
    "operation",
    "status",
    "duration_ms",
    "request_id",
    "method",
    "path",
    "status_code",
    "reservation_id",
    "input_overrun_tokens",
    "output_overrun_tokens",
)


class StructuredFormatter(logging.Formatter):
    """Render application records as one-line JSON with approved fields only."""

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", "application.log")
        if not isinstance(event, str) or not _EVENT_PATTERN.fullmatch(event):
            event = "application.log"

        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "severity": record.levelname,
            "logger": record.name,
            "event": event,
            "message": record.getMessage(),
        }
        metadata = {}
        for key in _APPROVED_METADATA:
            value = getattr(record, key, None)
            if key == "request_id":
                if isinstance(value, str) and is_valid_request_id(value):
                    metadata[key] = value.lower()
            elif key == "status_code":
                if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
                    metadata[key] = value
            elif key in _METADATA_STRING_PATTERNS:
                pattern = _METADATA_STRING_PATTERNS[key]
                if isinstance(value, str) and pattern.fullmatch(value):
                    metadata[key] = value
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                if key != "duration_ms" or math.isfinite(value):
                    metadata[key] = value
        if metadata:
            entry["metadata"] = metadata

        return json.dumps(entry, ensure_ascii=True, separators=(",", ":"))


request_id_context: ContextVar[str | None] = ContextVar(
    "nova_request_id", default=None
)


def is_valid_request_id(value: str) -> bool:
    """Return whether a supplied request ID uses an accepted UUID form."""

    return bool(_REQUEST_ID_PATTERN.fullmatch(value))


class RequestContextFilter(logging.Filter):
    """Attach the active, validated request ID to application log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = request_id_context.get()
        if request_id is not None and is_valid_request_id(request_id):
            record.request_id = request_id
        return True


class _FallbackStreamHandler(logging.StreamHandler):
    """Write structured output only when no process-level handler exists."""

    def emit(self, record: logging.LogRecord) -> None:
        # Respect handlers installed by Uvicorn, pytest, or an embedding host.
        # Propagation still makes the record visible to those handlers.
        if logging.getLogger().handlers:
            return
        super().emit(record)


def initialize_logging(level: str = "INFO") -> None:
    """Configure NOVA's logger namespace once without replacing root handlers."""

    normalized_level = level.upper()
    numeric_level = logging.getLevelName(normalized_level)
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unsupported logging level: {level}")

    app_logger = logging.getLogger(_LOGGER_NAME)
    app_logger.setLevel(numeric_level)

    if any(getattr(handler, _HANDLER_MARKER, False) for handler in app_logger.handlers):
        return

    handler = _FallbackStreamHandler(sys.stderr)
    handler.setFormatter(StructuredFormatter())
    handler.addFilter(RequestContextFilter())
    setattr(handler, _HANDLER_MARKER, True)
    app_logger.addHandler(handler)
    # Preserve compatibility with host handlers while avoiding duplicate output.
    app_logger.propagate = True
