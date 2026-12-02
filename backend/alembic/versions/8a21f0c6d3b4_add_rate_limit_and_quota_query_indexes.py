"""Add indexes for rate-limit cleanup and quota reservation queries.

Revision ID: 8a21f0c6d3b4
Revises: 103cdfc4f7dd
Create Date: 2026-11-29

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "8a21f0c6d3b4"
down_revision: Union[str, Sequence[str], None] = "103cdfc4f7dd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_login_rate_limits_window_started_at_id",
        "login_rate_limits",
        ["window_started_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_quota_reservations_provider_model_created_at",
        "ai_quota_reservations",
        ["provider", "model", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ai_quota_reservations_provider_model_created_at",
        table_name="ai_quota_reservations",
    )
    op.drop_index(
        "ix_login_rate_limits_window_started_at_id",
        table_name="login_rate_limits",
    )
