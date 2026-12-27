"""Deterministic cash-equity position sizing with hard risk vetoes."""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal

from deskpilot.contracts import (
    ZERO,
    FrozenModel,
    Side,
    SizingResult,
    ValidationError,
    round_paise,
)
from deskpilot.math.fees import FeeSchedule, estimate_order_fees

_DEFAULT_GAP_MULTIPLIER = Decimal("0.95")


class SizingInput(FrozenModel):
    equity: Decimal
    cash_available: Decimal
    risk_fraction: Decimal
    price_cap: Decimal
    stop_price: Decimal
    round_trip_friction_per_share: Decimal
    exposure_cap_fraction: Decimal
    current_symbol_exposure: Decimal = ZERO
    gap_shock_price: Decimal | None = None
    liquidity_cap_shares: int | None = None
    portfolio_cap_shares: int | None = None
    sector_exposure_current: Decimal = ZERO
    sector_exposure_cap: Decimal | None = None
    daily_loss_pct: Decimal = ZERO
    max_daily_loss_pct: Decimal = Decimal("0.02")
    drawdown_pct: Decimal = ZERO
    max_drawdown_pct: Decimal = Decimal("0.10")
    has_duplicate_exposure: bool = False
    fee_schedule: FeeSchedule | None = None


def _validate_sizing_input(inp: SizingInput) -> None:
    decimals = (
        ("equity", inp.equity),
        ("cash_available", inp.cash_available),
        ("risk_fraction", inp.risk_fraction),
        ("price_cap", inp.price_cap),
        ("stop_price", inp.stop_price),
        ("round_trip_friction_per_share", inp.round_trip_friction_per_share),
        ("exposure_cap_fraction", inp.exposure_cap_fraction),
        ("current_symbol_exposure", inp.current_symbol_exposure),
        ("sector_exposure_current", inp.sector_exposure_current),
        ("daily_loss_pct", inp.daily_loss_pct),
        ("max_daily_loss_pct", inp.max_daily_loss_pct),
        ("drawdown_pct", inp.drawdown_pct),
        ("max_drawdown_pct", inp.max_drawdown_pct),
    )
    for name, val in decimals:
        if not val.is_finite():
            raise ValidationError(f"{name} must be finite.")
    if inp.gap_shock_price is not None and (
        not inp.gap_shock_price.is_finite() or inp.gap_shock_price < 0
    ):
        raise ValidationError("gap_shock_price must be finite and non-negative.")
    if inp.sector_exposure_cap is not None and (
        not inp.sector_exposure_cap.is_finite() or inp.sector_exposure_cap < 0
    ):
        raise ValidationError("sector_exposure_cap must be finite and non-negative.")
    if inp.equity <= 0:
        raise ValidationError("equity must be positive.")
    if inp.price_cap <= 0:
        raise ValidationError("price_cap must be positive.")
    if inp.stop_price <= 0:
        raise ValidationError("stop_price must be positive.")
    if inp.stop_price >= inp.price_cap:
        raise ValidationError("stop_price must be strictly less than price_cap.")
    if inp.cash_available < 0:
        raise ValidationError("cash_available must be non-negative.")
    if inp.round_trip_friction_per_share < 0:
        raise ValidationError("round_trip_friction_per_share must be non-negative.")
    if inp.risk_fraction <= 0 or inp.risk_fraction > 1:
        raise ValidationError("risk_fraction must be in (0, 1].")
    if inp.exposure_cap_fraction <= 0 or inp.exposure_cap_fraction > 1:
        raise ValidationError("exposure_cap_fraction must be in (0, 1].")
    if inp.current_symbol_exposure < 0:
        raise ValidationError("current_symbol_exposure must be non-negative.")
    if inp.sector_exposure_current < 0:
        raise ValidationError("sector_exposure_current must be non-negative.")
    if inp.max_daily_loss_pct < 0:
        raise ValidationError("max_daily_loss_pct must be non-negative.")
    if inp.max_drawdown_pct < 0:
        raise ValidationError("max_drawdown_pct must be non-negative.")
    if inp.liquidity_cap_shares is not None and inp.liquidity_cap_shares < 0:
        raise ValidationError("liquidity_cap_shares must be non-negative.")
    if inp.portfolio_cap_shares is not None and inp.portfolio_cap_shares < 0:
        raise ValidationError("portfolio_cap_shares must be non-negative.")


def _max_affordable_shares(
    cash_available: Decimal,
    price_cap: Decimal,
    fee_schedule: FeeSchedule | None,
) -> int:
    hi = int((cash_available / price_cap).to_integral_value(rounding=ROUND_DOWN))
    if fee_schedule is None or hi == 0:
        return hi
    if Decimal(hi) * price_cap + estimate_order_fees(Side.BUY, hi, price_cap, fee_schedule) <= (
        cash_available
    ):
        return hi
    # Binary search handles nonlinear fee schedules and extreme price/cash ratios in O(log hi).
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cost = Decimal(mid) * price_cap + estimate_order_fees(
            Side.BUY, mid, price_cap, fee_schedule
        )
        if cost <= cash_available:
            lo = mid
        else:
            hi = mid - 1
    return lo


def compute_position_size(inp: SizingInput) -> SizingResult:
    """Compute floored whole-share size under risk, exposure, cash, liquidity, and veto rules.

    Tie-break order for `binding_constraint` when unvetoed:
    `["exposure", "risk", "cash", "liquidity", "portfolio"]`.
    """
    _validate_sizing_input(inp)

    raw_risk_budget = inp.equity * inp.risk_fraction
    per_share_risk = inp.price_cap - inp.stop_price + inp.round_trip_friction_per_share
    q_risk = int((raw_risk_budget / per_share_risk).to_integral_value(rounding=ROUND_DOWN))
    if Decimal(q_risk) * per_share_risk > raw_risk_budget:
        q_risk -= 1

    raw_exposure_remaining = max(
        ZERO, inp.equity * inp.exposure_cap_fraction - inp.current_symbol_exposure
    )
    q_exposure = int(
        (raw_exposure_remaining / inp.price_cap).to_integral_value(rounding=ROUND_DOWN)
    )
    if Decimal(q_exposure) * inp.price_cap > raw_exposure_remaining:
        q_exposure -= 1
    q_cash = _max_affordable_shares(inp.cash_available, inp.price_cap, inp.fee_schedule)

    unbounded_ref = max(q_risk, q_exposure, q_cash)
    q_liquidity = (
        inp.liquidity_cap_shares if inp.liquidity_cap_shares is not None else unbounded_ref
    )
    q_portfolio = (
        inp.portfolio_cap_shares if inp.portfolio_cap_shares is not None else unbounded_ref
    )
    q_raw = max(0, min(q_risk, q_exposure, q_cash, q_liquidity, q_portfolio))

    veto_reasons: list[str] = []
    if inp.daily_loss_pct >= inp.max_daily_loss_pct:
        veto_reasons.append("DAILY_LOSS_LIMIT")
    if inp.drawdown_pct >= inp.max_drawdown_pct:
        veto_reasons.append("MAX_DRAWDOWN_LIMIT")
    if inp.has_duplicate_exposure:
        veto_reasons.append("DUPLICATE_EXPOSURE")
    if (
        inp.sector_exposure_cap is not None
        and q_raw > 0
        and inp.sector_exposure_current + Decimal(q_raw) * inp.price_cap > inp.sector_exposure_cap
    ):
        veto_reasons.append("SECTOR_EXPOSURE_CAP")
    if q_raw == 0:
        veto_reasons.append("ZERO_QUANTITY")

    if veto_reasons:
        q_final = 0
        binding_constraint = "veto"
    else:
        q_final = q_raw
        caps = (
            ("exposure", q_exposure),
            ("risk", q_risk),
            ("cash", q_cash),
            ("liquidity", q_liquidity),
            ("portfolio", q_portfolio),
        )
        binding_constraint = next(name for name, qty in caps if qty == q_final)

    max_purchase_value = round_paise(Decimal(q_final) * inp.price_cap)
    estimated_entry_fees = (
        estimate_order_fees(Side.BUY, q_final, inp.price_cap, inp.fee_schedule)
        if inp.fee_schedule is not None and q_final > 0
        else ZERO
    )
    total_cash_required = round_paise(max_purchase_value + estimated_entry_fees)
    planned_loss_at_stop = round_paise(Decimal(q_final) * per_share_risk)
    gap_exit_price = (
        round_paise(inp.gap_shock_price)
        if inp.gap_shock_price is not None
        else round_paise(inp.stop_price * _DEFAULT_GAP_MULTIPLIER)
    )
    gap_loss_at_shock = round_paise(
        Decimal(q_final)
        * max(ZERO, inp.price_cap - gap_exit_price + inp.round_trip_friction_per_share)
    )

    return SizingResult(
        equity=inp.equity,
        cash_available=inp.cash_available,
        risk_budget=round_paise(raw_risk_budget),
        price_cap=inp.price_cap,
        stop_price=inp.stop_price,
        round_trip_friction_per_share=inp.round_trip_friction_per_share,
        exposure_remaining=round_paise(raw_exposure_remaining),
        q_risk=q_risk,
        q_exposure=q_exposure,
        q_cash=q_cash,
        q_liquidity=q_liquidity,
        q_portfolio=q_portfolio,
        q_final=q_final,
        binding_constraint=binding_constraint,
        max_purchase_value=max_purchase_value,
        estimated_entry_fees=estimated_entry_fees,
        total_cash_required=total_cash_required,
        planned_loss_at_stop=planned_loss_at_stop,
        gap_exit_price=gap_exit_price,
        gap_loss_at_shock=gap_loss_at_shock,
        veto_reasons=veto_reasons,
    )
