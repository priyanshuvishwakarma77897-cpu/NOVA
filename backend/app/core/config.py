
import ipaddress
import json
import re
from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

_PLACEHOLDER_HASH_KEY_MARKERS = (
    "changeme",
    "change_me",
    "change-me",
    "placeholder",
    "your_key",
    "your-key",
    "your_hash_key",
    "your-hash-key",
    "your_secret",
    "your-secret",
    "replace_me",
    "replace-me",
    "replace_with",
    "replace-with",
    "insert_here",
    "example_key",
    "example-key",
)

_WEAK_HASH_KEYS = {
    "0123456789abcdef0123456789abcdef",
    "abcdefghijklmnopqrstuvwxyz012345",
    "abcdefghijklmnopqrstuvwxyzabcdef",
}

_PREDICTABLE_HASH_KEY_SEQUENCES = (
    "qwertyui",
    "asdfghjk",
    "zxcvbnm",
    "1qaz2wsx",
    "qazwsxed",
    "0123456789abcdef",
)

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
)


def _has_repeating_pattern(value: str) -> bool:
    for period in range(1, len(value) // 2 + 1):
        pattern = value[:period]
        if value == (pattern * (len(value) // period + 1))[: len(value)]:
            return True
    return False


def _has_monotonic_run(value: str, min_length: int = 8) -> bool:
    run = 1
    prev_diff: int | None = None
    for prev, curr in zip(value, value[1:]):
        diff = ord(curr) - ord(prev)
        if diff in (1, -1) and (prev_diff is None or diff == prev_diff):
            run += 1
            if run >= min_length:
                return True
        else:
            run = 1
        prev_diff = diff
    return False


def _validate_port(port_str: str, host: str) -> None:
    if not port_str.isascii() or not port_str.isdigit():
        raise ValueError(f"ALLOWED_HOSTS entry has an invalid port: {host}")
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise ValueError(f"ALLOWED_HOSTS entry has an out-of-range port: {host}")


def _validate_allowed_host(host: str) -> None:
    if (
        "*" in host
        or "@" in host
        or any(ch.isspace() for ch in host)
        or "://" in host
        or "/" in host
        or "?" in host
        or "#" in host
    ):
        raise ValueError(
            f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
        )

    if host.startswith("["):
        closing = host.find("]")
        if closing == -1:
            raise ValueError(
                f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
            )
        ip_part = host[1:closing]
        remainder = host[closing + 1 :]
        try:
            ip_obj = ipaddress.ip_address(ip_part)
        except ValueError as exc:
            raise ValueError(
                f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
            ) from exc
        if ip_obj.version != 6:
            raise ValueError(
                f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
            )
        if remainder:
            if not remainder.startswith(":"):
                raise ValueError(
                    f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
                )
            _validate_port(remainder[1:], host)
        return

    if ":" in host:
        if host.count(":") == 1:
            host_part, port_str = host.split(":", 1)
            _validate_port(port_str, host)
        else:
            try:
                ipaddress.ip_address(host)
            except ValueError as exc:
                raise ValueError(
                    f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
                ) from exc
            return
    else:
        host_part = host

    try:
        ipaddress.ip_address(host_part)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(host_part):
            raise ValueError(
                f"ALLOWED_HOSTS entries must be hostnames or IP addresses: {host}"
            ) from None

_PLACEHOLDER_DB_PASSWORDS = {
    "your_password",
    "your-password",
    "password",
    "changeme",
    "change_me",
    "change-me",
    "placeholder",
    "replace_me",
    "replace-me",
    "replace_with_a_real_password",
    "example",
    "postgres",
    "123456",
    "12345678",
}


def _parse_string_list(value: Any) -> list[str]:
    """Parse list settings from Python lists, JSON arrays, or comma-separated strings."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "List setting must be valid JSON or comma-separated values."
                ) from exc
            if not isinstance(parsed, list):
                raise ValueError("List setting JSON value must be an array.")
            items = parsed
        else:
            items = raw.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(
            "List setting must be a list of strings or a comma-separated string."
        )

    cleaned: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("List setting entries must be strings.")
        stripped = item.strip()
        if stripped:
            cleaned.append(stripped)
    return cleaned


class Settings(BaseSettings):
    """Central application configuration."""

    APP_NAME: str = "Personal AI Assistant"
    APP_VERSION: str = "0.1.0"

    ENVIRONMENT: Literal["development", "testing", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    API_V1_PREFIX: str = "/api/v1"

    # AI provider configuration
    AI_PROVIDER: Literal["groq", "gemini"] = "groq"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.8-flash"
    GEMINI_TIMEOUT_SECONDS: int = Field(default=90, ge=1, le=300)

    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-20b"
    GROQ_TIMEOUT_SECONDS: int = Field(default=60, ge=1, le=300)

    # AI generation limits
    AI_MAX_OUTPUT_TOKENS: int = Field(default=1024, ge=1)

    # Groq API quota limits
    GROQ_RPM_LIMIT: int = Field(default=30, ge=1)
    GROQ_RPD_LIMIT: int = Field(default=1000, ge=1)
    GROQ_TPM_LIMIT: int = Field(default=8000, ge=1)
    GROQ_TPD_LIMIT: int = Field(default=200000, ge=1)

    # NOVA-enforced Gemini quota caps; configure these for the active plan.
    GEMINI_RPM_LIMIT: int = Field(default=30, ge=1)
    GEMINI_RPD_LIMIT: int = Field(default=1000, ge=1)
    GEMINI_TPM_LIMIT: int = Field(default=8000, ge=1)
    GEMINI_TPD_LIMIT: int = Field(default=200000, ge=1)

    # Login rate limiting
    AUTH_RATE_LIMIT_HASH_KEY: str = Field(min_length=32)

    AUTH_LOGIN_USER_IP_MAX_ATTEMPTS: int = Field(default=5, ge=1)
    AUTH_LOGIN_IP_MAX_ATTEMPTS: int = Field(default=30, ge=1)
    AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=900, ge=1)

    AI_QUOTA_THRESHOLD: float = Field(default=0.90, gt=0, le=1)

    # Database configuration
    DATABASE_URL: str = Field(min_length=1)
    DATABASE_CONNECT_TIMEOUT_SECONDS: int = Field(default=5, ge=1, le=30)

    # Authentication and session security
    SESSION_TTL_HOURS: int = Field(default=12, ge=1, le=168)

    # Reverse proxy, CORS, host, and cookie hardening
    TRUSTED_PROXIES: Annotated[list[str], NoDecode] = Field(default_factory=list)
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1"]
    )
    SECURE_COOKIES: bool = False

    @field_validator("AUTH_RATE_LIMIT_HASH_KEY")
    @classmethod
    def validate_auth_rate_limit_hash_key(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError("AUTH_RATE_LIMIT_HASH_KEY must not contain whitespace.")
        if len(set(value)) < 8:
            raise ValueError(
                "AUTH_RATE_LIMIT_HASH_KEY is too weak; use a high-entropy random value."
            )
        lowered = value.lower()
        if (
            lowered in _WEAK_HASH_KEYS
            or _has_repeating_pattern(lowered)
            or _has_monotonic_run(lowered)
            or any(marker in lowered for marker in _PLACEHOLDER_HASH_KEY_MARKERS)
            or any(seq in lowered for seq in _PREDICTABLE_HASH_KEY_SEQUENCES)
        ):
            raise ValueError(
                "AUTH_RATE_LIMIT_HASH_KEY must not use a placeholder or predictable value."
            )
        return value

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError(
                "DATABASE_URL must not be empty or have surrounding whitespace."
            )
        try:
            url = make_url(value)
        except ArgumentError as exc:
            raise ValueError("DATABASE_URL is not a valid database URL.") from exc

        if url.get_backend_name() != "postgresql":
            raise ValueError(
                "DATABASE_URL must use a PostgreSQL scheme (e.g., postgresql+psycopg://)."
            )
        if not url.database or not url.database.strip():
            raise ValueError("DATABASE_URL must specify a database name.")

        if url.password is not None:
            if not url.password.strip():
                raise ValueError(
                    "DATABASE_URL password must not be empty or whitespace."
                )
            if url.password.strip().lower() in _PLACEHOLDER_DB_PASSWORDS:
                raise ValueError(
                    "DATABASE_URL must not use a placeholder or weak password."
                )
        return value

    @field_validator("TRUSTED_PROXIES", mode="before")
    @classmethod
    def validate_trusted_proxies(cls, value: Any) -> list[str]:
        proxies = _parse_string_list(value)
        for proxy in proxies:
            if proxy == "*":
                raise ValueError("Wildcard '*' is not allowed in TRUSTED_PROXIES.")
            try:
                ipaddress.ip_network(proxy, strict=False)
            except ValueError as exc:
                raise ValueError(
                    f"TRUSTED_PROXIES entry must be an IP address or CIDR network: {proxy}"
                ) from exc
        return proxies

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def validate_cors_origins(cls, value: Any) -> list[str]:
        origins = _parse_string_list(value)
        for origin in origins:
            if origin == "*":
                raise ValueError("Wildcard '*' is not allowed in CORS_ORIGINS.")
            parsed = urlsplit(origin)
            try:
                port = parsed.port
            except ValueError as exc:
                raise ValueError(
                    f"CORS_ORIGINS entry has an invalid port: {origin}"
                ) from exc
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.netloc.endswith(":")
                or parsed.hostname is None
                or (port is not None and not (1 <= port <= 65535))
                or parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username is not None
                or parsed.password is not None
            ):
                raise ValueError(
                    f"CORS_ORIGINS entries must be bare http(s) origins without paths: {origin}"
                )
        return origins

    @field_validator("ALLOWED_HOSTS", mode="before")
    @classmethod
    def validate_allowed_hosts(cls, value: Any) -> list[str]:
        hosts = _parse_string_list(value)
        for host in hosts:
            if host == "*":
                raise ValueError("Wildcard '*' is not allowed in ALLOWED_HOSTS.")
            _validate_allowed_host(host)
        return hosts

    @model_validator(mode="after")
    def validate_security_settings(self):
        if self.ENVIRONMENT == "production":
            if self.DEBUG:
                raise ValueError("DEBUG must be disabled in production.")
            if not self.SECURE_COOKIES:
                raise ValueError("SECURE_COOKIES must be enabled in production.")
            if not self.ALLOWED_HOSTS:
                raise ValueError("ALLOWED_HOSTS must not be empty in production.")

            db_url = make_url(self.DATABASE_URL)
            if not db_url.password or not db_url.password.strip():
                raise ValueError("DATABASE_URL must include a password in production.")

            for origin in self.CORS_ORIGINS:
                if urlsplit(origin).scheme != "https":
                    raise ValueError(
                        "CORS_ORIGINS must use https:// in production."
                    )
        return self

    def is_ai_configured(self, provider: str | None = None) -> bool:
        """Return whether the active (or specified) AI provider has a non-empty API key."""
        selected = (
            provider if provider is not None else self.AI_PROVIDER
        ).lower().strip()
        if selected == "groq":
            return bool(self.GROQ_API_KEY and self.GROQ_API_KEY.strip())
        if selected == "gemini":
            return bool(self.GEMINI_API_KEY and self.GEMINI_API_KEY.strip())
        return False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


def is_ai_configured(config: Settings | None = None) -> bool:
    """Return whether the active AI provider is configured on the given settings."""
    active = settings if config is None else config
    return active.is_ai_configured()


@lru_cache
def get_settings() -> Settings:
    """Return cached application configuration."""

    return Settings()


settings = get_settings()
