"""SQLAlchemy 2.0 ORM models for DeskPilot's operational ledger and audit trail."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator, TypeEngine

from deskpilot.contracts import ZERO, ensure_utc, round_paise, utc_now


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetime that rejects naive binds and restores UTC on SQLite reads."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else ensure_utc(value)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ExactDecimal(TypeDecorator[Decimal]):
    """Stores Decimal as Numeric on PostgreSQL and exact text on SQLite (no float drift)."""

    impl = String(32)
    cache_ok = True

    def __init__(self, precision: int = 18, scale: int = 2, *, paise: bool = True) -> None:
        super().__init__()
        self.precision = precision
        self.scale = scale
        self.paise = paise

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Numeric(self.precision, self.scale, asdecimal=True))
        return dialect.type_descriptor(String(32))

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        val = round_paise(value) if self.paise else value
        return val if dialect.name == "postgresql" else str(val)

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
        return round_paise(dec) if self.paise else dec


Money = ExactDecimal(18, 2, paise=True)
Rate = ExactDecimal(12, 6, paise=False)


class Base(DeclarativeBase):
    """Declarative base for all DeskPilot operational tables."""


class AccountRow(Base):
    __tablename__ = "accounts"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    cash: Mapped[Decimal] = mapped_column(Money, nullable=False)
    equity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    daily_loss_pct: Mapped[Decimal] = mapped_column(Rate, nullable=False, default=ZERO)
    drawdown_pct: Mapped[Decimal] = mapped_column(Rate, nullable=False, default=ZERO)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class PositionRow(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("account_id", "symbol", name="uq_positions_account_symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("accounts.account_id"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_cost: Mapped[Decimal] = mapped_column(Money, nullable=False)


class SystemStateRow(Base):
    __tablename__ = "system_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    halted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    halt_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class ProposalRow(Base):
    __tablename__ = "proposals"

    proposal_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), nullable=False)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("accounts.account_id"), nullable=False
    )
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False)
    chat_id: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    variant: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    masked_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    as_of_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    expires_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    holding_sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    exit_policy: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price_cap: Mapped[Decimal] = mapped_column(Money, nullable=False)
    stop_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    cash_required: Mapped[Decimal] = mapped_column(Money, nullable=False)
    estimated_fees: Mapped[Decimal] = mapped_column(Money, nullable=False)
    planned_loss: Mapped[Decimal] = mapped_column(Money, nullable=False)
    gap_loss: Mapped[Decimal] = mapped_column(Money, nullable=False)
    gap_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    binding_constraint: Mapped[str] = mapped_column(String(64), nullable=False)
    model_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    ai_verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    disagreement_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    approval_token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class ApprovalRow(Base):
    __tablename__ = "approvals"

    approval_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    proposal_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("proposals.proposal_id"), unique=True, nullable=False
    )
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    chat_id: Mapped[str] = mapped_column(String(128), nullable=False)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    decided_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class CashReservationRow(Base):
    __tablename__ = "cash_reservations"

    reservation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    proposal_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("proposals.proposal_id"), unique=True, nullable=False
    )
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("accounts.account_id"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class OrderIntentRow(Base):
    __tablename__ = "order_intents"

    order_intent_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    proposal_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("proposals.proposal_id"), unique=True, nullable=False
    )
    client_order_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("accounts.account_id"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price_cap: Mapped[Decimal] = mapped_column(Money, nullable=False)
    stop_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    filled_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    total_fees: Mapped[Decimal] = mapped_column(Money, nullable=False, default=ZERO)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class OrderEventRow(Base):
    __tablename__ = "order_events"

    event_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_intent_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("order_intents.order_intent_id"), nullable=False
    )
    from_state: Mapped[str] = mapped_column(String(32), nullable=False)
    to_state: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class FillRow(Base):
    __tablename__ = "fills"

    fill_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    broker_fill_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    order_intent_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("order_intents.order_intent_id"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    fill_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    fees: Mapped[Decimal] = mapped_column(Money, nullable=False)
    filled_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class LedgerEntryRow(Base):
    __tablename__ = "ledger_entries"

    entry_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("accounts.account_id"), nullable=False
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    cash_delta: Mapped[Decimal] = mapped_column(Money, nullable=False)
    reserved_delta: Mapped[Decimal] = mapped_column(Money, nullable=False)
    shares_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    ref_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class OutboxEventRow(Base):
    __tablename__ = "outbox_events"

    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    ref_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    processed_at_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class AgentTraceRow(Base):
    __tablename__ = "agent_traces"

    trace_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), nullable=False)
    variant: Mapped[str] = mapped_column(String(16), nullable=False)
    role: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    output_json: Mapped[str] = mapped_column(Text, nullable=False)
    validation_ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    validation_errors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class AutopilotRecordRow(Base):
    """Autopilot decisions (with full agent reports), exits, and equity checkpoints."""

    __tablename__ = "autopilot_records"
    __table_args__ = (Index("ix_autopilot_records_kind_created", "kind", "created_at_utc"),)

    record_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    proposal_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class ExperimentRunRow(Base):
    __tablename__ = "experiment_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    code_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    summary_json: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
