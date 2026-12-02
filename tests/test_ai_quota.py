import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app.core.config import settings
from backend.app.models.ai_quota_reservation import AIQuotaReservation
from backend.app.models.ai_usage import AIUsage
from backend.app.services.ai import gemini as gemini_provider
from backend.app.services.ai import groq as groq_provider
from backend.app.services.ai import orchestrator
from backend.app.services.ai import provider as ai_provider
from backend.app.services.ai import usage_manager as quota
from backend.app.main import app


def _model_for(provider):
    return settings.GROQ_MODEL if provider == "groq" else settings.GEMINI_MODEL


def _set_provider_limits(monkeypatch, provider, value):
    for metric in ("RPM", "RPD", "TPM", "TPD"):
        monkeypatch.setattr(settings, f"{provider.upper()}_{metric}_LIMIT", value)


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_quota_threshold_boundaries_for_each_metric(monkeypatch, provider):
    _set_provider_limits(monkeypatch, provider, 20)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 0.5)
    thresholds = quota.get_quota_thresholds(provider)

    assert thresholds == {"rpm": 10, "rpd": 10, "tpm": 10, "tpd": 10}
    for metric, threshold in thresholds.items():
        usage_below = {name: 0 for name in thresholds}
        usage_below[metric] = threshold - 1
        assert quota.check_quota_limits(usage_below, provider)["allowed"]

        usage_at = {name: 0 for name in thresholds}
        usage_at[metric] = threshold
        result = quota.check_quota_limits(usage_at, provider)
        assert result["blocked"]
        assert result["exceeded"][metric]


def test_quota_limits_are_provider_specific(monkeypatch):
    _set_provider_limits(monkeypatch, "groq", 100)
    _set_provider_limits(monkeypatch, "gemini", 25)

    assert quota.get_quota_limits("groq") == {
        "rpm": 100,
        "rpd": 100,
        "tpm": 100,
        "tpd": 100,
    }
    assert quota.get_quota_limits("gemini") == {
        "rpm": 25,
        "rpd": 25,
        "tpm": 25,
        "tpd": 25,
    }
    with pytest.raises(ValueError, match="unsupported provider|not configured"):
        quota.get_quota_limits("unsupported")


class _QuotaReadSession:
    def __init__(self, reservations=()):
        self.reservations = list(reservations)
        self.statements = []

    def execute(self, statement):
        self.statements.append(str(statement))

    def scalars(self, _statement):
        return SimpleNamespace(all=lambda: self.reservations)


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_local_quota_availability_is_read_only_and_provider_specific(
    monkeypatch, provider
):
    _set_provider_limits(monkeypatch, provider, 100)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 0.9)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    db = _QuotaReadSession()

    availability = quota.get_local_quota_availability(
        db, provider, _model_for(provider), now=now
    )

    assert availability == "available"
    assert db.statements == ["SELECT pg_advisory_xact_lock(782342)"]
    assert db.reservations == []


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_local_quota_availability_counts_uncertain_reservations(
    monkeypatch, provider
):
    _set_provider_limits(monkeypatch, provider, 100)
    monkeypatch.setattr(settings, f"{provider.upper()}_TPM_LIMIT", 100)
    monkeypatch.setattr(settings, f"{provider.upper()}_TPD_LIMIT", 100)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 0.5)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    uncertain = SimpleNamespace(
        created_at=now,
        status="failed_uncertain",
        estimated_input_tokens=20,
        reserved_output_tokens=30,
        actual_input_tokens=None,
        actual_output_tokens=None,
    )
    db = _QuotaReadSession([uncertain])

    availability = quota.get_local_quota_availability(
        db, provider, _model_for(provider), now=now
    )

    assert availability == "exhausted"
    assert db.reservations == [uncertain]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_orchestrator_reserves_and_reconciles_selected_provider(
    monkeypatch, provider
):
    calls = {}

    def reserve(**kwargs):
        calls["reserve"] = kwargs
        return 42

    async def generate(_prompt):
        return {"content": "answer", "input_tokens": 7, "output_tokens": 3}

    def complete(reservation_id, actual_input_tokens, actual_output_tokens):
        calls["complete"] = (
            reservation_id,
            actual_input_tokens,
            actual_output_tokens,
        )

    monkeypatch.setattr(settings, "AI_PROVIDER", provider)
    monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY", "test-api-key")
    monkeypatch.setattr(orchestrator, "reserve_quota", reserve)
    monkeypatch.setattr(orchestrator, "generate_response", generate)
    monkeypatch.setattr(orchestrator, "complete_reservation", complete)

    response = asyncio.run(orchestrator.generate_ai_response("hello"))

    assert calls["reserve"]["provider"] == provider
    assert calls["reserve"]["model"] == _model_for(provider)
    assert calls["reserve"]["reserved_output_tokens"] == settings.AI_MAX_OUTPUT_TOKENS
    assert calls["complete"] == (42, 7, 3)
    assert response["provider"] == provider
    assert response["model"] == _model_for(provider)


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_missing_provider_credentials_reject_before_quota_reservation(
    monkeypatch, provider
):
    monkeypatch.setattr(settings, "AI_PROVIDER", provider)
    monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY", "  ")
    other_provider = "gemini" if provider == "groq" else "groq"
    monkeypatch.setattr(
        settings, f"{other_provider.upper()}_API_KEY", "test-secret-must-not-leak"
    )
    monkeypatch.setattr(
        orchestrator,
        "reserve_quota",
        lambda **_kwargs: pytest.fail("missing credentials must not reserve quota"),
    )
    monkeypatch.setattr(
        orchestrator,
        "generate_response",
        lambda _prompt: pytest.fail("missing credentials must not call a provider"),
    )

    with pytest.raises(RuntimeError, match="credentials are missing") as exc_info:
        asyncio.run(orchestrator.generate_ai_response("hello"))
    assert "test-secret-must-not-leak" not in str(exc_info.value)


def test_server_startup_logs_provider_without_calling_providers(monkeypatch, caplog):
    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    provider_calls = []

    async def unexpected_call(_prompt):
        provider_calls.append("called")
        raise AssertionError("startup must not call providers")

    monkeypatch.setattr(groq_provider, "generate_response", unexpected_call)
    monkeypatch.setattr(gemini_provider, "generate_response", unexpected_call)
    monkeypatch.setattr(ai_provider, "generate_groq_response", unexpected_call)
    monkeypatch.setattr(ai_provider, "generate_gemini_response", unexpected_call)
    monkeypatch.setattr(ai_provider, "generate_response", unexpected_call)

    async def start_and_stop():
        async with app.router.lifespan_context(app):
            pass

    caplog.set_level(logging.INFO, logger="backend.app.main")
    asyncio.run(start_and_stop())

    assert "Configured AI provider: gemini" in caplog.text
    assert "API_KEY" not in caplog.text
    assert provider_calls == []


def test_unsupported_provider_fails_before_reservation_or_provider_call(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "unsupported")
    monkeypatch.setattr(
        orchestrator,
        "reserve_quota",
        lambda **_kwargs: pytest.fail("reservation must not be attempted"),
    )
    monkeypatch.setattr(
        orchestrator,
        "generate_response",
        lambda _prompt: pytest.fail("external provider must not be called"),
    )

    with pytest.raises(ValueError, match="Unsupported AI provider"):
        asyncio.run(orchestrator.generate_ai_response("hello"))


def test_provider_failure_retains_reservation_as_uncertain(monkeypatch, caplog):
    calls = []

    async def fail_provider(_prompt):
        raise RuntimeError("provider unavailable api_key=secret-must-not-log")

    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_key")
    monkeypatch.setattr(orchestrator, "reserve_quota", lambda **_kwargs: 17)
    monkeypatch.setattr(orchestrator, "generate_response", fail_provider)
    monkeypatch.setattr(orchestrator, "mark_reservation_uncertain", calls.append)
    caplog.set_level(logging.ERROR, logger=orchestrator.__name__)

    with pytest.raises(orchestrator.AIOrchestrationError, match="reservation has been retained"):
        asyncio.run(orchestrator.generate_ai_response("hello"))
    assert calls == [17]

    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "ai.provider.failed"
    )
    assert record.provider == "groq"
    assert record.reservation_id == 17
    assert record.exception_type == "RuntimeError"
    assert "secret-must-not-log" not in caplog.text


@pytest.mark.parametrize("choices", [[], [SimpleNamespace(message=None)]])
def test_groq_provider_rejects_empty_choices_or_missing_message(monkeypatch, choices):
    class FakeCompletions:
        async def create(self, **_kwargs):
            return SimpleNamespace(
                choices=choices,
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

    class FakeAsyncGroq:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_key")
    monkeypatch.setattr(groq_provider, "AsyncGroq", FakeAsyncGroq)

    with pytest.raises(RuntimeError):
        asyncio.run(groq_provider.generate_response("hello"))


def test_reserve_quota_aligns_created_at_with_query_clock(monkeypatch):
    fixed_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    captured = {}

    class FakeDatetime:
        @staticmethod
        def now(_tz=None):
            return fixed_now

    class FakeScalarsResult:
        def all(self):
            return []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def begin(self):
            return self

        def execute(self, _stmt):
            return None

        def scalars(self, _stmt):
            return FakeScalarsResult()

        def add(self, obj):
            captured["reservation"] = obj

        def flush(self):
            captured["reservation"].id = 99

    monkeypatch.setattr(quota, "datetime", FakeDatetime)
    monkeypatch.setattr(quota, "SessionLocal", lambda: FakeSession())

    reservation_id = quota.reserve_quota("groq", settings.GROQ_MODEL, 5, 10)

    assert reservation_id == 99
    assert captured["reservation"].created_at == fixed_now


@pytest.mark.parametrize(
    ("provider", "expected_model"),
    [("groq", settings.GROQ_MODEL), ("gemini", settings.GEMINI_MODEL)],
)
def test_cli_show_header_displays_active_model_for_all_providers(
    monkeypatch, capsys, provider, expected_model
):
    from backend.app import cli

    monkeypatch.setattr(settings, "AI_PROVIDER", provider)
    cli.show_header()
    output = capsys.readouterr().out
    assert provider in output
    assert expected_model in output


@pytest.mark.parametrize(
    "provider_result",
    [
        {"content": "answer", "input_tokens": None, "output_tokens": 2},
        {"content": "answer", "input_tokens": 2},
    ],
)
def test_incomplete_provider_usage_retains_reservation(monkeypatch, provider_result):
    retained = []

    async def generate(_prompt):
        return provider_result

    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(orchestrator, "reserve_quota", lambda **_kwargs: 19)
    monkeypatch.setattr(orchestrator, "generate_response", generate)
    monkeypatch.setattr(orchestrator, "mark_reservation_uncertain", retained.append)

    with pytest.raises(orchestrator.AIOrchestrationError):
        asyncio.run(orchestrator.generate_ai_response("hello"))
    assert retained == [19]


def test_reconciliation_failure_does_not_return_provider_response(monkeypatch):
    async def generate(_prompt):
        return {"content": "answer", "input_tokens": 2, "output_tokens": 1}

    def fail_reconciliation(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(settings, "AI_PROVIDER", "groq")
    monkeypatch.setattr(orchestrator, "reserve_quota", lambda **_kwargs: 23)
    monkeypatch.setattr(orchestrator, "generate_response", generate)
    monkeypatch.setattr(orchestrator, "complete_reservation", fail_reconciliation)

    with pytest.raises(orchestrator.AIOrchestrationError, match="usage reconciliation failed"):
        asyncio.run(orchestrator.generate_ai_response("hello"))


@pytest.mark.parametrize(
    "usage_fields, expected_output",
    [
        (
            {
                "prompt_token_count": 11,
                "candidates_token_count": 5,
                "thoughts_token_count": 7,
            },
            12,
        ),
        ({"prompt_token_count": 11, "candidates_token_count": 5}, 5),
    ],
)
def test_gemini_provider_applies_output_cap_and_maps_reported_usage(
    monkeypatch, usage_fields, expected_output
):
    captured = {}
    response = SimpleNamespace(
        text="gemini answer",
        usage_metadata=SimpleNamespace(**usage_fields),
    )

    class FakeClient:
        def __init__(self, **_kwargs):
            self.aio = self
            self.models = self

        async def generate_content(self, **kwargs):
            captured.update(kwargs)
            return response

        async def aclose(self):
            captured["closed"] = True

    monkeypatch.setattr(gemini_provider.genai, "Client", FakeClient)
    result = asyncio.run(gemini_provider.generate_response("hello"))

    assert captured["config"].max_output_tokens == settings.AI_MAX_OUTPUT_TOKENS
    assert captured["model"] == settings.GEMINI_MODEL
    assert result == {
        "content": "gemini answer",
        "input_tokens": 11,
        "output_tokens": expected_output,
    }
    assert captured["closed"]


def test_gemini_provider_rejects_incomplete_usage_metadata(monkeypatch):
    class FakeClient:
        def __init__(self, **_kwargs):
            self.aio = self
            self.models = self

        async def generate_content(self, **_kwargs):
            return SimpleNamespace(
                text="answer",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=2,
                    candidates_token_count=None,
                ),
            )

        async def aclose(self):
            pass

    monkeypatch.setattr(gemini_provider.genai, "Client", FakeClient)
    with pytest.raises(RuntimeError, match="incomplete token usage"):
        asyncio.run(gemini_provider.generate_response("hello"))


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_reservation_reconciliation_persists_overrun_and_future_checks_use_actual(
    session_factory, monkeypatch, caplog, provider
):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 1.0)
    _set_provider_limits(monkeypatch, provider, 100)
    monkeypatch.setattr(settings, f"{provider.upper()}_TPM_LIMIT", 12)
    caplog.set_level(logging.WARNING, logger=quota.__name__)

    reservation_id = quota.reserve_quota(provider, _model_for(provider), 2, 3)
    quota.complete_reservation(reservation_id, actual_input_tokens=6, actual_output_tokens=7)

    with session_factory() as db:
        reservation = db.get(AIQuotaReservation, reservation_id)
        usage = db.scalar(select(AIUsage).where(AIUsage.provider == provider))
        assert reservation.provider == provider
        assert reservation.status == "completed"
        assert reservation.actual_input_tokens == 6
        assert reservation.actual_output_tokens == 7
        assert usage.input_tokens == 6
        assert usage.output_tokens == 7

    assert "input_overrun_tokens=4" in caplog.text
    assert "output_overrun_tokens=4" in caplog.text
    with pytest.raises(quota.QuotaExceededError):
        quota.reserve_quota(provider, _model_for(provider), 0, 1)


def test_gemini_thinking_tokens_count_toward_subsequent_quota_checks(
    session_factory, monkeypatch
):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 1.0)
    _set_provider_limits(monkeypatch, "gemini", 100)
    monkeypatch.setattr(settings, "GEMINI_TPM_LIMIT", 10)

    reservation_id = quota.reserve_quota("gemini", settings.GEMINI_MODEL, 1, 5)
    # 4 visible candidate tokens + 6 thinking tokens, both reported by Gemini.
    quota.complete_reservation(reservation_id, actual_input_tokens=1, actual_output_tokens=10)

    with session_factory() as db:
        reservation = db.get(AIQuotaReservation, reservation_id)
        assert reservation.actual_output_tokens == 10
        assert quota._get_reserved_tokens(reservation) == 11

    # The next projected TPM usage includes the completed actual usage (11)
    # plus this request's reservation (1), so it must be rejected.
    with pytest.raises(quota.QuotaExceededError):
        quota.reserve_quota("gemini", settings.GEMINI_MODEL, 0, 1)


def test_uncertain_provider_failure_counts_reserved_usage(session_factory, monkeypatch):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    reservation_id = quota.reserve_quota("groq", settings.GROQ_MODEL, 8, 12)

    quota.mark_reservation_uncertain(reservation_id)

    with session_factory() as db:
        reservation = db.get(AIQuotaReservation, reservation_id)
        assert reservation.status == "failed_uncertain"
        assert quota._get_reserved_tokens(reservation) == 20


def test_reconciliation_database_failure_rolls_back_reservation(
    session_factory, monkeypatch
):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    reservation_id = quota.reserve_quota("groq", settings.GROQ_MODEL, 8, 12)

    def fail_usage_insert(*_args, **_kwargs):
        raise RuntimeError("simulated usage insert failure")

    monkeypatch.setattr(quota, "AIUsage", fail_usage_insert)
    with pytest.raises(RuntimeError, match="simulated usage insert failure"):
        quota.complete_reservation(reservation_id, 7, 10)

    with session_factory() as db:
        reservation = db.get(AIQuotaReservation, reservation_id)
        assert reservation.status == "reserved"
        assert reservation.actual_input_tokens is None
        assert reservation.actual_output_tokens is None
        assert db.scalar(select(AIUsage)) is None


def test_abandoned_reservations_age_out_of_rolling_day_quota(
    session_factory, monkeypatch
):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 1.0)
    _set_provider_limits(monkeypatch, "groq", 100)
    monkeypatch.setattr(settings, "GROQ_TPD_LIMIT", 2)
    old_created_at = datetime.now(timezone.utc) - timedelta(hours=24, minutes=1)

    with session_factory.begin() as db:
        abandoned = AIQuotaReservation(
            provider="groq",
            model=settings.GROQ_MODEL,
            estimated_input_tokens=500,
            reserved_output_tokens=500,
            status="reserved",
            created_at=old_created_at,
        )
        db.add(abandoned)
        db.flush()
        abandoned_id = abandoned.id

    new_reservation_id = quota.reserve_quota("groq", settings.GROQ_MODEL, 0, 1)

    with session_factory() as db:
        assert db.get(AIQuotaReservation, abandoned_id).status == "reserved"
        assert db.get(AIQuotaReservation, new_reservation_id) is not None


def test_concurrent_reservations_cannot_exceed_configured_limit(
    session_factory, monkeypatch
):
    monkeypatch.setattr(quota, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "AI_QUOTA_THRESHOLD", 1.0)
    _set_provider_limits(monkeypatch, "groq", 100)
    monkeypatch.setattr(settings, "GROQ_RPD_LIMIT", 6)

    def attempt(_index):
        try:
            quota.reserve_quota("groq", settings.GROQ_MODEL, 0, 1)
            return "reserved"
        except quota.QuotaExceededError:
            return "limited"

    with ThreadPoolExecutor(max_workers=12) as executor:
        results = list(executor.map(attempt, range(12)))

    assert results.count("reserved") == 5
    assert results.count("limited") == 7
    with session_factory() as db:
        assert len(list(db.scalars(select(AIQuotaReservation)))) == 5
