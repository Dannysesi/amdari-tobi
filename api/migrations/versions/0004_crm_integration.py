"""add eligible_at, held on leads and programme_info, upcoming_sessions on settings

Revision ID: 0004_crm_integration
Revises: 0003_lead_form_name
Create Date: 2026-12-24 20:30:00

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0004_crm_integration"
down_revision: str | None = "0003_lead_form_name"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "leads",
        sa.Column("held", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "settings",
        sa.Column("programme_info", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "settings",
        sa.Column(
            "upcoming_sessions", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )


def downgrade() -> None:
    op.drop_column("settings", "upcoming_sessions")
    op.drop_column("settings", "programme_info")
    op.drop_column("leads", "held")
    op.drop_column("leads", "eligible_at")
