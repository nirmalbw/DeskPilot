"""Initial DeskPilot operational schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _money_type() -> sa.types.TypeEngine[Any]:
    if op.get_bind().dialect.name == "postgresql":
        return sa.Numeric(18, 2)
    return sa.String(length=32)


def _rate_type() -> sa.types.TypeEngine[Any]:
    if op.get_bind().dialect.name == "postgresql":
        return sa.Numeric(12, 6)
    return sa.String(length=32)


def upgrade() -> None:
    money = _money_type()
    rate = _rate_type()

    op.create_table(
        "accounts",
        sa.Column("account_id", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("cash", money, nullable=False),
        sa.Column("equity", money, nullable=False),
        sa.Column("daily_loss_pct", rate, nullable=False),
        sa.Column("drawdown_pct", rate, nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "system_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("halted", sa.Boolean(), nullable=False),
        sa.Column("halt_reason", sa.Text(), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "positions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "account_id", sa.String(64), sa.ForeignKey("accounts.account_id"), nullable=False
        ),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("avg_cost", money, nullable=False),
        sa.UniqueConstraint("account_id", "symbol", name="uq_positions_account_symbol"),
    )

    op.create_table(
        "proposals",
        sa.Column("proposal_id", sa.String(128), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), nullable=False),
        sa.Column(
            "account_id", sa.String(64), sa.ForeignKey("accounts.account_id"), nullable=False
        ),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("chat_id", sa.String(128), nullable=False),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("variant", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("masked_symbol", sa.String(64), nullable=False),
        sa.Column("side", sa.String(16), nullable=False),
        sa.Column("as_of_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("holding_sessions", sa.Integer(), nullable=False),
        sa.Column("exit_policy", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price_cap", money, nullable=False),
        sa.Column("stop_price", money, nullable=False),
        sa.Column("cash_required", money, nullable=False),
        sa.Column("estimated_fees", money, nullable=False),
        sa.Column("planned_loss", money, nullable=False),
        sa.Column("gap_loss", money, nullable=False),
        sa.Column("gap_price", money, nullable=False),
        sa.Column("binding_constraint", sa.String(64), nullable=False),
        sa.Column("model_probability", sa.Float(), nullable=True),
        sa.Column("ai_verdict", sa.String(32), nullable=False),
        sa.Column("risk_passed", sa.Boolean(), nullable=False),
        sa.Column("disagreement_note", sa.Text(), nullable=False),
        sa.Column("evidence_ids_json", sa.Text(), nullable=False),
        sa.Column("approval_token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "approvals",
        sa.Column("approval_id", sa.String(128), primary_key=True),
        sa.Column(
            "proposal_id",
            sa.String(128),
            sa.ForeignKey("proposals.proposal_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("chat_id", sa.String(128), nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=True, unique=True),
        sa.Column("decided_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "cash_reservations",
        sa.Column("reservation_id", sa.String(128), primary_key=True),
        sa.Column(
            "proposal_id",
            sa.String(128),
            sa.ForeignKey("proposals.proposal_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "account_id", sa.String(64), sa.ForeignKey("accounts.account_id"), nullable=False
        ),
        sa.Column("amount", money, nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "order_intents",
        sa.Column("order_intent_id", sa.String(128), primary_key=True),
        sa.Column(
            "proposal_id",
            sa.String(128),
            sa.ForeignKey("proposals.proposal_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("client_order_id", sa.String(128), nullable=False, unique=True),
        sa.Column(
            "account_id", sa.String(64), sa.ForeignKey("accounts.account_id"), nullable=False
        ),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("side", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price_cap", money, nullable=False),
        sa.Column("stop_price", money, nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("broker_order_id", sa.String(128), nullable=True),
        sa.Column("filled_qty", sa.Integer(), nullable=False),
        sa.Column("avg_fill_price", money, nullable=True),
        sa.Column("total_fees", money, nullable=False),
        sa.Column("error_message", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "order_events",
        sa.Column("event_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "order_intent_id",
            sa.String(128),
            sa.ForeignKey("order_intents.order_intent_id"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(32), nullable=False),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "fills",
        sa.Column("fill_id", sa.String(128), primary_key=True),
        sa.Column("broker_fill_id", sa.String(128), nullable=False, unique=True),
        sa.Column(
            "order_intent_id",
            sa.String(128),
            sa.ForeignKey("order_intents.order_intent_id"),
            nullable=False,
        ),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("fill_price", money, nullable=False),
        sa.Column("fees", money, nullable=False),
        sa.Column("filled_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "ledger_entries",
        sa.Column("entry_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "account_id", sa.String(64), sa.ForeignKey("accounts.account_id"), nullable=False
        ),
        sa.Column("entry_type", sa.String(32), nullable=False),
        sa.Column("cash_delta", money, nullable=False),
        sa.Column("reserved_delta", money, nullable=False),
        sa.Column("shares_delta", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("ref_id", sa.String(128), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "outbox_events",
        sa.Column("event_id", sa.String(128), primary_key=True),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("ref_id", sa.String(128), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at_utc", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "agent_traces",
        sa.Column("trace_id", sa.String(128), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), nullable=False),
        sa.Column("variant", sa.String(16), nullable=False),
        sa.Column("role", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("tool_version", sa.String(64), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("output_json", sa.Text(), nullable=False),
        sa.Column("validation_ok", sa.Boolean(), nullable=False),
        sa.Column("validation_errors_json", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "experiment_runs",
        sa.Column("run_id", sa.String(128), primary_key=True),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("code_revision", sa.String(64), nullable=False),
        sa.Column("summary_json", sa.Text(), nullable=False),
        sa.Column("artifact_path", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("experiment_runs")
    op.drop_table("agent_traces")
    op.drop_table("outbox_events")
    op.drop_table("ledger_entries")
    op.drop_table("fills")
    op.drop_table("order_events")
    op.drop_table("order_intents")
    op.drop_table("cash_reservations")
    op.drop_table("approvals")
    op.drop_table("proposals")
    op.drop_table("positions")
    op.drop_table("system_state")
    op.drop_table("accounts")
