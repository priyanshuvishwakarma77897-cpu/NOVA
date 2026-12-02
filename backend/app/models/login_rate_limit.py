
from datetime import datetime

from sqlalchemy import (
    DateTime,
    CheckConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database.base import Base


class LoginRateLimit(Base):
    __tablename__ = "login_rate_limits"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Examples: username_ip, ip
    scope: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )

    # HMAC-SHA-256 hash of the relevant identifier.
    key_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    failure_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    blocked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "failure_count >= 0",
            name="ck_login_rate_limits_failure_count_nonnegative",
        ),
        UniqueConstraint(
            "scope",
            "key_hash",
            name="uq_login_rate_limits_scope_key",
        ),
        Index(
            "ix_login_rate_limits_updated_at",
            "updated_at",
        ),
        Index(
            "ix_login_rate_limits_window_started_at_id",
            "window_started_at",
            "id",
        ),
    )
