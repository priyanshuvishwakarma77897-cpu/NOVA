import asyncio
import json
import logging

import pytest

from backend.app.core.logging import StructuredFormatter, initialize_logging


def _app_logger():
    return logging.getLogger("backend.app")


def test_initialization_adds_one_structured_handler_and_sets_level():
    logger = _app_logger()
    original_handlers = logger.handlers[:]
    original_level = logger.level
    original_propagate = logger.propagate
    try:
        logger.handlers.clear()
        initialize_logging("DEBUG")
        assert logger.level == logging.DEBUG
        assert len(logger.handlers) == 1
        assert isinstance(logger.handlers[0].formatter, StructuredFormatter)
    finally:
        logger.handlers[:] = original_handlers
        logger.setLevel(original_level)
        logger.propagate = original_propagate


@pytest.mark.parametrize(
    ("configured", "expected"),
    [("DEBUG", logging.DEBUG), ("INFO", logging.INFO), ("ERROR", logging.ERROR)],
)
def test_configurable_logging_levels(configured, expected):
    logger = _app_logger()
    old_level = logger.level
    try:
        initialize_logging(configured)
        assert logger.level == expected
    finally:
        logger.setLevel(old_level)


def test_repeated_initialization_does_not_add_handlers():
    logger = _app_logger()
    original_handlers = logger.handlers[:]
    original_level = logger.level
    original_propagate = logger.propagate
    try:
        logger.handlers.clear()
        initialize_logging("INFO")
        configured_handlers = logger.handlers[:]
        initialize_logging("WARNING")
        assert logger.handlers == configured_handlers
        assert logger.level == logging.WARNING
    finally:
        logger.handlers[:] = original_handlers
        logger.setLevel(original_level)
        logger.propagate = original_propagate


def test_structured_formatter_includes_required_fields_and_approved_metadata():
    record = logging.LogRecord(
        name="backend.app.services.example",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Usage exceeded",
        args=(),
        exc_info=None,
    )
    record.event = "ai.usage.overrun"
    record.provider = "groq"
    record.operation = "quota.reconcile"
    record.status = "completed"
    record.duration_ms = 12.5
    record.reservation_id = 17
    record.unapproved = "must not be serialized"

    entry = json.loads(StructuredFormatter().format(record))

    assert entry["timestamp"].endswith("Z")
    assert entry["severity"] == "WARNING"
    assert entry["logger"] == "backend.app.services.example"
    assert entry["event"] == "ai.usage.overrun"
    assert entry["message"] == "Usage exceeded"
    assert entry["metadata"] == {
        "provider": "groq",
        "operation": "quota.reconcile",
        "status": "completed",
        "duration_ms": 12.5,
        "reservation_id": 17,
    }
    assert "unapproved" not in entry


def test_structured_metadata_rejects_injection_and_unapproved_values():
    record = logging.LogRecord(
        name="backend.app.example",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="safe",
        args=(),
        exc_info=None,
    )
    record.event = "application.startup"
    record.provider = "groq\\nseverity=CRITICAL"
    record.operation = "operation\\nforged"
    record.duration_ms = True

    entry = json.loads(StructuredFormatter().format(record))
    assert entry["event"] == "application.startup"
    assert "metadata" not in entry


def test_startup_log_uses_structured_event_metadata(monkeypatch, caplog):
    import asyncio

    from backend.app.core.config import settings
    from backend.app.main import app

    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    caplog.set_level(logging.INFO, logger="backend.app.main")

    async def start_and_stop():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(start_and_stop())

    record = next(item for item in caplog.records if item.name == "backend.app.main")
    assert record.event == "application.startup"
    assert record.provider == "gemini"


def test_cli_failure_log_uses_safe_structured_metadata(monkeypatch, caplog, capsys):
    from backend.app import cli

    monkeypatch.setattr(cli, "show_header", lambda: None)
    prompts = iter(["hello", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))

    async def fail_request(_prompt):
        raise RuntimeError("sensitive exception detail")

    monkeypatch.setattr(cli, "generate_ai_response", fail_request)
    caplog.set_level(logging.ERROR, logger="backend.app.cli")

    assert asyncio.run(cli.main()) == 1
    record = next(item for item in caplog.records if item.name == "backend.app.cli")
    assert record.event == "cli.unexpected_error"
    assert record.exception_type == "RuntimeError"
    assert "sensitive exception detail" not in record.getMessage()
    assert "REQUEST STOPPED" in capsys.readouterr().out


def test_formatter_does_not_serialize_exception_or_sensitive_extra_fields():
    record = logging.LogRecord(
        name="backend.app.example",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Request failed (exception_type=RuntimeError)",
        args=(),
        exc_info=None,
    )
    record.password = "password-sentinel"
    record.api_key = "api-key-sentinel"
    record.access_token = "token-sentinel"
    record.prompt = "prompt-sentinel"
    record.database_url = "postgres://user:password-sentinel@host/db"

    output = StructuredFormatter().format(record)
    assert "password-sentinel" not in output
    assert "api-key-sentinel" not in output
    assert "token-sentinel" not in output
    assert "prompt-sentinel" not in output
    assert "postgres://" not in output


def test_invalid_event_name_falls_back_to_safe_constant():
    record = logging.LogRecord(
        name="backend.app.example",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="safe message",
        args=(),
        exc_info=None,
    )
    record.event = "forged\nseverity=CRITICAL"
    assert json.loads(StructuredFormatter().format(record))["event"] == "application.log"


def test_existing_named_loggers_remain_in_application_namespace():
    assert logging.getLogger("backend.app.main").name == "backend.app.main"
    assert logging.getLogger("backend.app.cli").name == "backend.app.cli"


def test_cli_print_behavior_is_preserved(monkeypatch, capsys):
    from backend.app import cli

    monkeypatch.setattr(cli, "show_header", lambda: print("header"))
    prompts = iter(["quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))

    assert asyncio.run(cli.main()) == 0
    output = capsys.readouterr().out
    assert "header" in output
    assert "Goodbye!" in output
