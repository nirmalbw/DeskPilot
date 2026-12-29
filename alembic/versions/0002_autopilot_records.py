"""Add autopilot decision and equity records.

Revision ID: 0002_autopilot_records
Revises: 0001_initial
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_autopilot_records"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "autopilot_records",
        sa.Column("record_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("proposal_id", sa.String(128), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_autopilot_records_kind_created", "autopilot_records", ["kind", "created_at_utc"]
    )


def downgrade() -> None:
    op.drop_index("ix_autopilot_records_kind_created", table_name="autopilot_records")
    op.drop_table("autopilot_records")
