
from backend.app.core.config import settings

from backend.app.services.ai.gemini import (
    generate_response as generate_gemini_response,
)

from backend.app.services.ai.groq import (
    generate_response as generate_groq_response,
)


def get_provider_model(provider: str) -> str:
    """Return the configured model for a supported provider."""
    normalized_provider = provider.lower().strip()
    if normalized_provider == "groq":
        return settings.GROQ_MODEL
    if normalized_provider == "gemini":
        return settings.GEMINI_MODEL
    raise ValueError(f"Unsupported AI provider: {provider}")


async def generate_response(prompt: str) -> dict:
    """Generate an AI response using the configured provider."""

    provider = settings.AI_PROVIDER.lower().strip()
    get_provider_model(provider)

    if provider == "groq":
        return await generate_groq_response(prompt)

    if provider == "gemini":
        return await generate_gemini_response(prompt)

    raise ValueError(f"Unsupported AI provider: {provider}")
