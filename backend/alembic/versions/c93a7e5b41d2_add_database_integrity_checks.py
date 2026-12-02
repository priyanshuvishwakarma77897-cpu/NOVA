"""Add database checks for quota and login rate-limit invariants.

Revision ID: c93a7e5b41d2
Revises: 8a21f0c6d3b4
Create Date: 2026-11-29

"""

from typing import Sequence, Union

from alembic import op


revision: str = "c93a7e5b41d2"
down_revision: Union[str, Sequence[str], None] = "8a21f0c6d3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_ai_quota_reservations_token_counts_valid",
        "ai_quota_reservations",
        "estimated_input_tokens >= 0 "
        "AND reserved_output_tokens > 0 "
        "AND (actual_input_tokens IS NULL OR actual_input_tokens >= 0) "
        "AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0)",
    )
    op.create_check_constraint(
        "ck_ai_quota_reservations_status_valid",
        "ai_quota_reservations",
        "status IN ('reserved', 'completed', 'failed_uncertain')",
    )
    op.create_check_constraint(
        "ck_ai_usage_token_counts_nonnegative",
        "ai_usage",
        "input_tokens >= 0 AND output_tokens >= 0",
    )
    op.create_check_constraint(
        "ck_login_rate_limits_failure_count_nonnegative",
        "login_rate_limits",
        "failure_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_login_rate_limits_failure_count_nonnegative",
        "login_rate_limits",
        type_="check",
    )
    op.drop_constraint(
        "ck_ai_usage_token_counts_nonnegative",
        "ai_usage",
        type_="check",
    )
    op.drop_constraint(
        "ck_ai_quota_reservations_status_valid",
        "ai_quota_reservations",
        type_="check",
    )
    op.drop_constraint(
        "ck_ai_quota_reservations_token_counts_valid",
        "ai_quota_reservations",
        type_="check",
    )
