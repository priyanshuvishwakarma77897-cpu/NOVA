from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database.base import Base


class AIQuotaReservation(Base):
    __tablename__ = "ai_quota_reservations"

    id: Mapped[int] = mapped_column(primary_key=True)

    provider: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    model: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    estimated_input_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    reserved_output_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    actual_input_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    actual_output_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="reserved",
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        CheckConstraint(
            "estimated_input_tokens >= 0 "
            "AND reserved_output_tokens > 0 "
            "AND (actual_input_tokens IS NULL OR actual_input_tokens >= 0) "
            "AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0)",
            name="ck_ai_quota_reservations_token_counts_valid",
        ),
        CheckConstraint(
            "status IN ('reserved', 'completed', 'failed_uncertain')",
            name="ck_ai_quota_reservations_status_valid",
        ),
        Index(
            "ix_ai_quota_reservations_provider_model_created_at",
            "provider",
            "model",
            "created_at",
        ),
    )
