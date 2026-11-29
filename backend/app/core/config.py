
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central application configuration."""

    APP_NAME: str = "Personal AI Assistant"
    APP_VERSION: str = "0.1.0"

    ENVIRONMENT: Literal["development", "testing", "production"] = "development"
    DEBUG: bool = False

    API_V1_PREFIX: str = "/api/v1"

    # AI provider configuration
    AI_PROVIDER: Literal["groq", "gemini"] = "groq"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.8-flash"

    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-20b"

    # AI generation limits
    AI_MAX_OUTPUT_TOKENS: int = Field(default=1024, ge=1)

    # Groq API quota limits
    GROQ_RPM_LIMIT: int = Field(default=30, ge=1)
    GROQ_RPD_LIMIT: int = Field(default=1000, ge=1)
    GROQ_TPM_LIMIT: int = Field(default=8000, ge=1)
    GROQ_TPD_LIMIT: int = Field(default=200000, ge=1)

    AI_QUOTA_THRESHOLD: float = Field(default=0.90, gt=0, le=1)

    # Database configuration
    DATABASE_URL: str = Field(min_length=1)

    # Authentication and session security
    SESSION_TTL_HOURS: int = Field(default=12, ge=1, le=168)

    @model_validator(mode="after")
    def validate_security_settings(self):
        if self.ENVIRONMENT == "production" and self.DEBUG:
            raise ValueError("DEBUG must be disabled in production.")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application configuration."""

    return Settings()


settings = get_settings()
