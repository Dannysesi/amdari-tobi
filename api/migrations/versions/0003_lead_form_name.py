"""add form_name to leads

Revision ID: 0003_lead_form_name
Revises: 0002_crm_webhooks
Create Date: 2026-12-24 19:15:00

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_lead_form_name"
down_revision: str | None = "0002_crm_webhooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("leads", sa.Column("form_name", sa.String(length=160), nullable=True))


def downgrade() -> None:
    op.drop_column("leads", "form_name")
