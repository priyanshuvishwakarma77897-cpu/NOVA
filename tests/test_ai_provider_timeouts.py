import asyncio
from types import SimpleNamespace

from backend.app.core.config import settings
from backend.app.services.ai import gemini, groq


def test_groq_uses_configured_timeout_and_disables_retries(monkeypatch):
    captured = {}

    class Completions:
        async def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1),
            )

    class Client:
        chat = SimpleNamespace(completions=Completions())

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    def make_client(**kwargs):
        captured.update(kwargs)
        return Client()

    monkeypatch.setattr(groq, "AsyncGroq", make_client)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "configured")
    monkeypatch.setattr(settings, "GROQ_TIMEOUT_SECONDS", 47)

    result = asyncio.run(groq.generate_response("hello"))

    assert result["content"] == "ok"
    assert captured["timeout"] == 47
    assert captured["max_retries"] == 0


def test_gemini_uses_configured_timeout_and_single_attempt(monkeypatch):
    captured = {}

    class Models:
        async def generate_content(self, **kwargs):
            return SimpleNamespace(
                text="ok",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=2, candidates_token_count=1
                ),
            )

    class AsyncClient:
        models = Models()

        async def aclose(self):
            pass

    def make_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(aio=AsyncClient())

    monkeypatch.setattr(gemini.genai, "Client", make_client)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "configured")
    monkeypatch.setattr(settings, "GEMINI_TIMEOUT_SECONDS", 83)

    result = asyncio.run(gemini.generate_response("hello"))

    assert result["content"] == "ok"
    options = captured["http_options"]
    assert options.timeout == 83_000
    assert options.retry_options.attempts == 1
