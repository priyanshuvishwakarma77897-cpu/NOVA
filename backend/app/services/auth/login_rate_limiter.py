"""PostgreSQL-backed login rate limiting.

Callers own the transaction. The advisory locks acquired here live until that
transaction commits or rolls back, so checking and changing buckets is atomic
with respect to other login attempts for the same identifiers.
"""

import hashlib
import hmac
import ipaddress
import math
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models.login_rate_limit import LoginRateLimit


class InvalidClientIPError(ValueError):
    """Raised only when the ASGI peer address is not a valid IP literal."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_identifier(scope: str, identifier: str) -> str:
    message = f"{scope}:{identifier}".encode("utf-8")
    return hmac.new(
        settings.AUTH_RATE_LIMIT_HASH_KEY.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()


def _get_client_ip(client_ip: str) -> str:
    try:
        return str(ipaddress.ip_address(client_ip))
    except ValueError as exc:
        raise InvalidClientIPError("Invalid client IP address.") from exc


def _get_buckets(username: str, client_ip: str) -> list[dict[str, str | int]]:
    normalized_ip = _get_client_ip(client_ip)
    identity = _hash_identifier(
        "username_ip", f"{username.casefold()}\0{normalized_ip}"
    )
    ip_key = _hash_identifier("ip", normalized_ip)
    return [
        {
            "scope": "username_ip",
            "key_hash": identity,
            "limit": settings.AUTH_LOGIN_USER_IP_MAX_ATTEMPTS,
        },
        {
            "scope": "ip",
            "key_hash": ip_key,
            "limit": settings.AUTH_LOGIN_IP_MAX_ATTEMPTS,
        },
    ]


def lock_login_rate_limit_buckets(
    db: Session, username: str, client_ip: str
) -> None:
    """Lock both relevant buckets in deterministic order until txn end."""
    buckets = _get_buckets(username, client_ip)
    lock_rate_limit_keys(
        db,
        ((str(bucket["scope"]), str(bucket["key_hash"])) for bucket in buckets),
    )


def lock_rate_limit_keys(
    db: Session, keys: Iterable[tuple[str, str]]
) -> None:
    """Acquire transaction advisory locks for hashed rate-limit keys in order."""
    lock_ids = sorted(
        int.from_bytes(
            hashlib.sha256(
                f"{scope}:{key_hash}".encode("ascii")
            ).digest()[:8],
            byteorder="big",
            signed=True,
        )
        for scope, key_hash in set(keys)
    )
    for lock_id in lock_ids:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": lock_id},
        )


def check_login_rate_limit(
    db: Session, username: str, client_ip: str
) -> int | None:
    """Return retry seconds if blocked; caller must hold the bucket locks."""
    now = _now()
    window = timedelta(seconds=settings.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS)
    retry_after: int | None = None
    for bucket in _get_buckets(username, client_ip):
        record = db.scalar(
            select(LoginRateLimit).where(
                LoginRateLimit.scope == bucket["scope"],
                LoginRateLimit.key_hash == bucket["key_hash"],
            )
        )
        if record is None:
            continue

        window_end = record.window_started_at + window
        if (
            record.window_started_at > now - window
            and record.failure_count >= int(bucket["limit"])
            and window_end > now
        ):
            bucket_retry_after = max(
                1, math.ceil((window_end - now).total_seconds())
            )
            retry_after = max(retry_after or 0, bucket_retry_after)
    return retry_after


def record_failed_login(
    db: Session, username: str, client_ip: str
) -> None:
    """Increment both buckets; the caller commits this failed attempt."""
    now = _now()
    window = timedelta(seconds=settings.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS)
    cutoff = now - window
    buckets = _get_buckets(username, client_ip)
    for bucket in buckets:
        record = db.scalar(
            select(LoginRateLimit).where(
                LoginRateLimit.scope == bucket["scope"],
                LoginRateLimit.key_hash == bucket["key_hash"],
            )
        )
        if record is None:
            record = LoginRateLimit(
                scope=bucket["scope"],
                key_hash=bucket["key_hash"],
                window_started_at=now,
                failure_count=1,
                blocked_until=None,
                updated_at=now,
            )
            db.add(record)
        elif record.window_started_at <= cutoff:
            record.window_started_at = now
            record.failure_count = 1
            record.blocked_until = None
        else:
            record.failure_count += 1

        record.updated_at = now
        if record.failure_count >= int(bucket["limit"]):
            record.blocked_until = record.window_started_at + window
    db.flush()


def reset_identity_failures(
    db: Session, username: str, client_ip: str
) -> None:
    """Clear only the username/IP bucket; caller must hold its advisory lock."""
    identity_bucket = _get_buckets(username, client_ip)[0]
    db.execute(
        delete(LoginRateLimit).where(
            LoginRateLimit.scope == identity_bucket["scope"],
            LoginRateLimit.key_hash == identity_bucket["key_hash"],
        )
    )
