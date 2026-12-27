"""Shared frozen contracts, money rules, identifiers, states, and errors.

Conventions (agreed before parallel worker dispatch, contract_version="1.0.0"):
- Internal timestamps: timezone-aware UTC (`datetime` with `tzinfo=timezone.utc`).
- Display timestamps: `Asia/Kolkata` (IST) via `to_ist()`.
- Currency: INR represented strictly as `Decimal`, quantized half-up to ₹0.01 (`PAISE`).
- NSE tick size: ₹0.05 (`NSE_TICK`). Order cap prices are floored to valid ticks.
- Share quantities: non-negative integers (`int`), rounded down (floor) for buys.
- Mode defaults to `TradingMode.PAPER`. Real-money execution stays hard-disabled.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

CONTRACT_VERSION = "1.0.0"
IST = ZoneInfo("Asia/Kolkata")
PAISE = Decimal("0.01")
NSE_TICK = Decimal("0.05")
ZERO = Decimal("0.00")


def load_env_file(path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE lines from .env into os.environ without overriding existing vars."""
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and value:
            os.environ.setdefault(key, value)


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Naive datetime is forbidden; pass timezone-aware UTC datetime.")
    return dt.astimezone(UTC)


def to_ist(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(IST)


def format_ist(dt: datetime) -> str:
    return to_ist(dt).strftime("%Y-%m-%d %H:%M:%S IST")


def round_paise(amount: Decimal) -> Decimal:
    return amount.quantize(PAISE, rounding=ROUND_HALF_UP)


def floor_tick(price: Decimal, tick: Decimal = NSE_TICK) -> Decimal:
    if tick <= 0:
        raise ValueError("Tick size must be positive.")
    return (price / tick).to_integral_value(rounding=ROUND_DOWN) * tick


class TradingMode(StrEnum):
    PAPER = "PAPER"
    SANDBOX = "SANDBOX"
    LIVE_DISABLED = "LIVE_DISABLED"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderState(StrEnum):
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    APPROVED = "APPROVED"
    PENDING_SUBMISSION = "PENDING_SUBMISSION"
    SUBMITTED = "SUBMITTED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    PARTIAL_FILL = "PARTIAL_FILL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    FROZEN_MANUAL_REVIEW = "FROZEN_MANUAL_REVIEW"


class AgentVerdict(StrEnum):
    PASS = "PASS"
    VETO = "VETO"
    ABSTAIN = "ABSTAIN"


class Variant(StrEnum):
    A = "A"  # Quant + deterministic risk rules
    B = "B"  # A + single AI reviewer
    C = "C"  # A + Bull & Bear + Risk Manager (no rebuttal)
    D = "D"  # C + 1 rebuttal round


class DeskPilotError(Exception):
    """Base error for DeskPilot domain failures."""


class ValidationError(DeskPilotError):
    """Invalid domain input, schema violation, or stale/missing data."""


class RiskVetoError(DeskPilotError):
    """Hard risk rule veto — cannot be overridden by user or LLM."""


class DuplicateApprovalError(DeskPilotError):
    """Duplicate or already-consumed approval attempt."""


class ApprovalExpiredError(DeskPilotError):
    """Approval token or proposal expired before consumption."""


class SystemHaltedError(DeskPilotError):
    """Kill switch / halt active; new exposure is blocked."""


class UnauthorizedApprovalError(DeskPilotError):
    """Sender, chat, account, mode, or webhook secret mismatch."""


class LiveTradingDisabledError(DeskPilotError):
    """Real-money execution is disabled by safety policy."""


class EvidenceValidationError(DeskPilotError):
    """Agent output failed strict citation, unit, operator, or schema checks."""


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvidenceItem(FrozenModel):
    evidence_id: str
    metric: str
    value: float | int | str
    unit: str
    source: str
    cutoff_utc: datetime
    masked_symbol: str
    relative_session: int

    @field_validator("value", mode="before")
    @classmethod
    def _reject_bool_value(cls, v: object) -> object:
        if isinstance(v, bool):
            raise ValueError("Boolean is not allowed as numeric EvidenceItem.value.")
        return v


class Citation(FrozenModel):
    evidence_id: str
    operator: Literal["<", "<=", ">", ">=", "==", "!="]
    claimed_value: float | int | str
    threshold: float | int | str | None = None
    unit: str
    claim: str = Field(max_length=240)

    @field_validator("claimed_value", "threshold", mode="before")
    @classmethod
    def _reject_bool_nums(cls, v: object) -> object:
        if isinstance(v, bool):
            raise ValueError("Boolean is not allowed as numeric Citation value/threshold.")
        return v


class RoleReport(FrozenModel):
    role: Literal["bull", "bear", "bull_rebuttal", "bear_rebuttal", "single_reviewer"]
    stance: Literal["SUPPORT", "OPPOSE", "ABSTAIN"]
    summary: str = Field(max_length=600)
    invalidation_condition: str = Field(max_length=300)
    citations: list[Citation]


class RiskReviewOutput(FrozenModel):
    verdict: AgentVerdict
    reason_codes: list[str]
    summary: str = Field(max_length=600)
    counterargument: str = Field(max_length=400)
    citations: list[Citation]


class SizingResult(FrozenModel):
    equity: Decimal
    cash_available: Decimal
    risk_budget: Decimal
    price_cap: Decimal
    stop_price: Decimal
    round_trip_friction_per_share: Decimal
    exposure_remaining: Decimal
    q_risk: int
    q_exposure: int
    q_cash: int
    q_liquidity: int
    q_portfolio: int
    q_final: int
    binding_constraint: str
    max_purchase_value: Decimal
    estimated_entry_fees: Decimal
    total_cash_required: Decimal
    planned_loss_at_stop: Decimal
    gap_exit_price: Decimal
    gap_loss_at_shock: Decimal
    veto_reasons: list[str] = Field(default_factory=list)


class ProposalSnapshot(FrozenModel):
    proposal_id: str
    snapshot_id: str
    account_id: str
    mode: TradingMode = TradingMode.PAPER
    variant: Variant = Variant.D
    symbol: str
    masked_symbol: str
    side: Side = Side.BUY
    as_of_utc: datetime
    expires_at_utc: datetime
    holding_sessions: int = 5
    exit_policy: str = "Exit at open t+6 or earlier if stop hit (conservative gap fill)"
    quantity: int
    price_cap: Decimal
    stop_price: Decimal
    cash_required: Decimal
    estimated_fees: Decimal
    planned_loss: Decimal
    gap_loss: Decimal
    gap_price: Decimal
    binding_constraint: str
    model_probability: float | None = None
    ai_verdict: AgentVerdict
    risk_passed: bool
    disagreement_note: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    approval_token: str
    is_simulated: bool = True


# Canonical Section 3 synthetic hand-verifiable benchmark constants.
SECTION3_FIXTURE = {
    "symbol": "ACME-SYN",
    "masked_symbol": "SYN_001",
    "equity": Decimal("100000.00"),
    "cash": Decimal("100000.00"),
    "risk_fraction": Decimal("0.005"),
    "price_cap": Decimal("250.00"),
    "stop_price": Decimal("240.00"),
    "friction_per_share": Decimal("1.00"),
    "exposure_cap_fraction": Decimal("0.10"),
    "gap_price": Decimal("230.00"),
    "expected_risk_budget": Decimal("500.00"),
    "expected_q_risk": 45,
    "expected_q_exposure": 40,
    "expected_q_final": 40,
    "expected_binding": "exposure",
    "expected_max_purchase": Decimal("10000.00"),
    "expected_planned_loss": Decimal("440.00"),
    "expected_gap_loss": Decimal("840.00"),
}
