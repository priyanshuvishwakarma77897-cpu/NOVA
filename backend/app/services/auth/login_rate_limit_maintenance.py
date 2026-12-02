"""Explicit maintenance for expired PostgreSQL login rate-limit records.

This service is intentionally not called by authentication routes. The caller
owns the transaction and must commit or roll it back after this function
returns.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models.login_rate_limit import LoginRateLimit
from backend.app.services.auth.login_rate_limiter import lock_rate_limit_keys

RETENTION_PERIOD = timedelta(hours=24)
DEFAULT_CLEANUP_BATCH_SIZE = 500
MAX_CLEANUP_BATCH_SIZE = 5_000


def cleanup_expired_login_rate_limits(
    db: Session,
    *,
    batch_size: int = DEFAULT_CLEANUP_BATCH_SIZE,
    now: datetime | None = None,
) -> int:
    """Delete at most one batch of rows expired for at least 24 hours.

    Advisory locks use the same deterministic hashed-key lock IDs as login
    transactions. After acquiring them, this function rechecks eligibility
    and locks rows before deletion, so a login that refreshed a bucket cannot
    have its active record removed. This function never commits.
    """
    if isinstance(batch_size, bool) or not 1 <= batch_size <= MAX_CLEANUP_BATCH_SIZE:
        raise ValueError(
            f"batch_size must be between 1 and {MAX_CLEANUP_BATCH_SIZE}"
        )

    cleanup_time = now or datetime.now(timezone.utc)
    if cleanup_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    cutoff = cleanup_time - timedelta(
        seconds=settings.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS
    ) - RETENTION_PERIOD
    inactive_block = or_(
        LoginRateLimit.blocked_until.is_(None),
        LoginRateLimit.blocked_until <= cleanup_time,
    )

    candidates = db.execute(
        select(
            LoginRateLimit.id,
            LoginRateLimit.scope,
            LoginRateLimit.key_hash,
        )
        .where(LoginRateLimit.window_started_at <= cutoff, inactive_block)
        .order_by(LoginRateLimit.window_started_at, LoginRateLimit.id)
        .limit(batch_size)
    ).all()
    if not candidates:
        return 0

    candidate_ids = [row.id for row in candidates]
    lock_rate_limit_keys(
        db,
        ((row.scope, row.key_hash) for row in candidates),
    )

    eligible_ids = list(
        db.scalars(
            select(LoginRateLimit.id)
            .where(
                LoginRateLimit.id.in_(candidate_ids),
                LoginRateLimit.window_started_at <= cutoff,
                inactive_block,
            )
            .with_for_update(skip_locked=True)
        )
    )
    if not eligible_ids:
        return 0

    result = db.execute(
        delete(LoginRateLimit).where(
            LoginRateLimit.id.in_(eligible_ids),
            LoginRateLimit.window_started_at <= cutoff,
            inactive_block,
        )
    )
    return int(result.rowcount or 0)
