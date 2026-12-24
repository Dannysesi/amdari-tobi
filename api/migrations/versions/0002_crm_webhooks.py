"""crm webhooks and delivery tracking

Revision ID: 0002_crm_webhooks
Revises: 9f839163040f
Create Date: 2026-12-24 14:06:00

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_crm_webhooks"
down_revision: str | None = "9f839163040f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("crm_created_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.drop_constraint("ck_calls_type", "calls", type_="check")
    op.create_check_constraint(
        "ck_calls_type",
        "calls",
        "type IN ('first_call', 'onboarding', 'callback', 'browser_test')",
    )

    op.add_column("calls", sa.Column("wants_booking_link", sa.Boolean(), nullable=True))
    op.add_column("calls", sa.Column("callback_at", sa.String(length=64), nullable=True))
    op.add_column(
        "calls",
        sa.Column("do_not_call", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "calls",
        sa.Column("analysis_received_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "calls",
        sa.Column("crm_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "calls",
        sa.Column("crm_next_try_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("calls", sa.Column("crm_last_error", sa.Text(), nullable=True))
    op.create_index("ix_calls_crm_next_try_at", "calls", ["crm_next_try_at"])


def downgrade() -> None:
    op.drop_index("ix_calls_crm_next_try_at", table_name="calls")
    op.drop_column("calls", "crm_last_error")
    op.drop_column("calls", "crm_next_try_at")
    op.drop_column("calls", "crm_attempts")
    op.drop_column("calls", "analysis_received_at")
    op.drop_column("calls", "do_not_call")
    op.drop_column("calls", "callback_at")
    op.drop_column("calls", "wants_booking_link")

    op.drop_constraint("ck_calls_type", "calls", type_="check")
    op.create_check_constraint(
        "ck_calls_type",
        "calls",
        "type IN ('first_call', 'onboarding', 'callback')",
    )

    op.drop_column("leads", "crm_created_at")
