
from google import genai
from google.genai import types

from backend.app.core.config import settings


async def generate_response(prompt: str) -> dict:
    """Generate a Gemini response with actual token usage."""

    if not settings.GEMINI_API_KEY:
        raise RuntimeError("Gemini API key is not configured.")

    client = genai.Client(
        api_key=settings.GEMINI_API_KEY,
        http_options=types.HttpOptions(
            timeout=settings.GEMINI_TIMEOUT_SECONDS * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    ).aio

    try:
        response = await client.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=settings.AI_MAX_OUTPUT_TOKENS,
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini returned an empty response.")

        usage = response.usage_metadata

        if usage is None:
            raise RuntimeError("Gemini did not return token usage.")

        if (
            usage.prompt_token_count is None
            or usage.candidates_token_count is None
        ):
            raise RuntimeError("Gemini returned incomplete token usage.")

        return {
            "content": response.text,
            "input_tokens": usage.prompt_token_count,
            "output_tokens": (
                usage.candidates_token_count
                + (getattr(usage, "thoughts_token_count", None) or 0)
            ),
        }

    finally:
        await client.aclose()
