"""Narrow read-only market snapshot tools with strict schemas and cutoff checks."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import Field, field_validator, model_validator

from deskpilot.contracts import (
    DeskPilotError,
    EvidenceItem,
    FrozenModel,
    ValidationError,
    ensure_utc,
)
from deskpilot.math.stress import gap_shock_impact

TOOL_VERSION = "1.0.0"

_FEATURE_UNITS: dict[str, str] = {
    "momentum_5d": "ratio",
    "mom_5d": "ratio",
    "momentum_20d": "ratio",
    "mom_20d": "ratio",
    "rolling_vol_20d": "daily_std",
    "vol_20d": "daily_std",
    "vol_z_20d": "z_score",
    "atr_pct": "ratio",
    "ret_1d": "ratio",
    "ret_5d": "ratio",
    "rsi_14": "index",
    "model_p_pos_net_5d": "probability",
    "adv_20d_shares": "shares",
}


_MASKED_SYMBOL_RE = re.compile(r"^[A-Za-z]{2,8}_\d{1,6}$")


class MarketSnapshot(FrozenModel):
    """Anonymized, cutoff-stamped snapshot exposed to read-only agent tools."""

    snapshot_id: str = Field(min_length=1, max_length=64)
    masked_symbol: str = Field(min_length=1, max_length=32)
    cutoff_utc: datetime
    relative_session: int
    price_cap: Decimal
    stop_price: Decimal
    friction_per_share: Decimal
    quantity: int
    features: dict[str, float]
    model_prob: float | None  # None when no forecast model backs the trade.
    adv_20d_shares: int
    gap_shock_price: float
    sector_note: str = Field(default="", max_length=1000)

    @field_validator("cutoff_utc")
    @classmethod
    def _validate_cutoff_utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("masked_symbol")
    @classmethod
    def _validate_masked_symbol(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("masked_symbol must not be empty.")
        upper = cleaned.upper()
        if upper.endswith((".NS", ".BO")):
            raise ValueError("Real exchange ticker suffixes are forbidden; use masked_symbol.")
        if not _MASKED_SYMBOL_RE.fullmatch(cleaned):
            raise ValueError("masked_symbol must match masked format (e.g., SYN_001, MASK_01).")
        return cleaned

    @model_validator(mode="after")
    def _validate_numbers(self) -> MarketSnapshot:
        if self.quantity < 0 or self.adv_20d_shares < 0:
            raise ValueError("quantity and adv_20d_shares must be non-negative.")
        for name, dec_val in (
            ("price_cap", self.price_cap),
            ("stop_price", self.stop_price),
            ("friction_per_share", self.friction_per_share),
        ):
            if not dec_val.is_finite() or dec_val < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
        if self.model_prob is not None and not (0.0 <= self.model_prob <= 1.0):
            raise ValueError("model_prob must be finite and in [0.0, 1.0].")
        if not math.isfinite(self.gap_shock_price) or self.gap_shock_price < 0.0:
            raise ValueError("gap_shock_price must be finite and non-negative.")
        for key, val in self.features.items():
            if not math.isfinite(val):
                raise ValueError(f"feature {key!r} must be finite.")
        return self


class ToolResult(FrozenModel):
    """Typed return envelope for read-only tool calls."""

    ok: bool
    tool_name: str
    tool_version: str = TOOL_VERSION
    items: list[EvidenceItem] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: Callable[[MarketSnapshot], list[EvidenceItem]]
    timeout_s: float = 2.0


def _ev_id(snap: MarketSnapshot, metric: str) -> str:
    return f"ev_{snap.snapshot_id}_{metric}"


def _make_item(
    snap: MarketSnapshot,
    metric: str,
    value: float | int | str,
    unit: str,
    source: str,
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=_ev_id(snap, metric),
        metric=metric,
        value=value,
        unit=unit,
        source=source,
        cutoff_utc=ensure_utc(snap.cutoff_utc),
        masked_symbol=snap.masked_symbol,
        relative_session=snap.relative_session,
    )


def get_features(snap: MarketSnapshot) -> list[EvidenceItem]:
    """Return cutoff-stamped engineered features from the snapshot."""
    items: list[EvidenceItem] = []
    for metric, val in sorted(snap.features.items()):
        unit = _FEATURE_UNITS.get(metric, "ratio")
        items.append(_make_item(snap, metric, float(val), unit, "snapshot_features_v1"))
    return items


def get_model_forecast(snap: MarketSnapshot) -> list[EvidenceItem]:
    """Return calibrated probability forecast from the snapshot, if there is one."""
    if snap.model_prob is None:
        return []
    return [
        _make_item(
            snap,
            "model_p_pos_net_5d",
            float(snap.model_prob),
            "probability",
            "model_forecast_v1",
        )
    ]


def get_liquidity(snap: MarketSnapshot) -> list[EvidenceItem]:
    """Return 20-day ADV and order participation ratio."""
    items = [
        _make_item(snap, "adv_20d_shares", snap.adv_20d_shares, "shares", "liquidity_tool_v1"),
    ]
    if snap.adv_20d_shares > 0:
        ratio = round(snap.quantity / snap.adv_20d_shares, 6)
        items.append(_make_item(snap, "order_adv_ratio", ratio, "ratio", "liquidity_tool_v1"))
    return items


def run_stress_scenario(snap: MarketSnapshot) -> list[EvidenceItem]:
    """Compute conservative gap-shock and stop-level losses via pure math engine."""
    gap = gap_shock_impact(
        quantity=snap.quantity,
        entry_price=snap.price_cap,
        shock_price=Decimal(str(snap.gap_shock_price)),
        friction_per_share=snap.friction_per_share,
    )
    stop = gap_shock_impact(
        quantity=snap.quantity,
        entry_price=snap.price_cap,
        shock_price=snap.stop_price,
        friction_per_share=snap.friction_per_share,
    )
    return [
        _make_item(
            snap,
            "gap_stress_loss",
            float(gap.total_loss),
            "INR",
            "python_stress_engine_v1",
        ),
        _make_item(
            snap,
            "gap_loss_per_share",
            float(gap.loss_per_share),
            "INR",
            "python_stress_engine_v1",
        ),
        _make_item(
            snap,
            "planned_stop_loss",
            float(stop.total_loss),
            "INR",
            "python_stress_engine_v1",
        ),
    ]


TOOL_REGISTRY: dict[str, ToolSpec] = {
    "get_features": ToolSpec(
        name="get_features",
        description="Read engineered market features strictly at snapshot cutoff.",
        handler=get_features,
    ),
    "get_model_forecast": ToolSpec(
        name="get_model_forecast",
        description="Read positive-net-return probability forecast at snapshot cutoff.",
        handler=get_model_forecast,
    ),
    "get_liquidity": ToolSpec(
        name="get_liquidity",
        description="Read 20-day average daily volume and order participation ratio.",
        handler=get_liquidity,
    ),
    "run_stress_scenario": ToolSpec(
        name="run_stress_scenario",
        description="Run deterministic gap-shock and stop-level loss calculation.",
        handler=run_stress_scenario,
    ),
}


def call_tool(name: str, snap: MarketSnapshot, *, timeout_s: float | None = None) -> ToolResult:
    """Invoke a registered read-only tool with a timeout and typed error return."""
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        return ToolResult(
            ok=False,
            tool_name=name,
            error_code="UNKNOWN_TOOL",
            error_message=f"Tool {name!r} is not registered.",
        )

    limit = spec.timeout_s if timeout_s is None else timeout_s
    if limit <= 0:
        return ToolResult(
            ok=False,
            tool_name=name,
            error_code="INVALID_TIMEOUT",
            error_message="timeout_s must be positive.",
        )

    # ponytail: single-worker executor enforces timeout without new deps; cancel if hung.
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(spec.handler, snap)
    timed_out = False
    try:
        items = future.result(timeout=limit)
        cutoff = ensure_utc(snap.cutoff_utc)
        for item in items:
            if ensure_utc(item.cutoff_utc) > cutoff:
                raise ValidationError(f"Tool {name!r} returned future data past cutoff_utc.")
        return ToolResult(ok=True, tool_name=name, items=items)
    except FuturesTimeoutError:
        timed_out = True
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        return ToolResult(
            ok=False,
            tool_name=name,
            error_code="TOOL_TIMEOUT",
            error_message=f"Tool {name!r} exceeded timeout of {limit}s.",
        )
    except (DeskPilotError, ValueError) as exc:
        return ToolResult(
            ok=False,
            tool_name=name,
            error_code="TOOL_ERROR",
            error_message=str(exc),
        )
    finally:
        if not timed_out:
            executor.shutdown(wait=True)


def build_evidence_pack(snap: MarketSnapshot) -> list[EvidenceItem]:
    """Build the full typed, cutoff-stamped evidence pack from all registered tools."""
    cutoff = ensure_utc(snap.cutoff_utc)
    evidence: list[EvidenceItem] = []
    for tool_name in TOOL_REGISTRY:
        result = call_tool(tool_name, snap)
        if not result.ok:
            raise ValidationError(f"{result.error_code}: {result.error_message}")
        evidence.extend(result.items)
    for item in evidence:
        if ensure_utc(item.cutoff_utc) > cutoff:
            raise ValidationError(f"Evidence {item.evidence_id!r} exceeds snapshot cutoff_utc.")
    return evidence
