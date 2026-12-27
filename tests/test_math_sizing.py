"""Unit and Hypothesis property tests for DeskPilot pure financial math."""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError as PydanticValidationError

from deskpilot.contracts import SECTION3_FIXTURE, ZERO, Side, ValidationError, round_paise
from deskpilot.math import (
    DEFAULT_NSE_DELIVERY_FEES,
    FeeSchedule,
    SizingInput,
    apply_slippage,
    brier_score,
    compute_position_size,
    doubled_friction,
    equity_curve_metrics,
    estimate_order_fees,
    estimate_round_trip_cost,
    gap_shock_impact,
    historical_vector_stress,
    paired_moving_block_bootstrap,
    reliability_bins,
)


def _section3_input(**overrides: object) -> SizingInput:
    base: dict[str, object] = {
        "equity": SECTION3_FIXTURE["equity"],
        "cash_available": SECTION3_FIXTURE["cash"],
        "risk_fraction": SECTION3_FIXTURE["risk_fraction"],
        "price_cap": SECTION3_FIXTURE["price_cap"],
        "stop_price": SECTION3_FIXTURE["stop_price"],
        "round_trip_friction_per_share": SECTION3_FIXTURE["friction_per_share"],
        "exposure_cap_fraction": SECTION3_FIXTURE["exposure_cap_fraction"],
        "gap_shock_price": SECTION3_FIXTURE["gap_price"],
    }
    base.update(overrides)
    return SizingInput.model_validate(base)


def test_section3_exact_fixture() -> None:
    res = compute_position_size(_section3_input())

    assert res.risk_budget == SECTION3_FIXTURE["expected_risk_budget"]
    assert res.q_risk == SECTION3_FIXTURE["expected_q_risk"]
    assert res.q_exposure == SECTION3_FIXTURE["expected_q_exposure"]
    assert res.q_final == SECTION3_FIXTURE["expected_q_final"]
    assert res.binding_constraint == SECTION3_FIXTURE["expected_binding"]
    assert res.max_purchase_value == SECTION3_FIXTURE["expected_max_purchase"]
    assert res.planned_loss_at_stop == SECTION3_FIXTURE["expected_planned_loss"]
    assert res.gap_loss_at_shock == SECTION3_FIXTURE["expected_gap_loss"]
    assert res.estimated_entry_fees == ZERO
    assert res.total_cash_required == Decimal("10000.00")
    assert res.veto_reasons == []


def test_nonlinear_fee_cash_affordability_reduction() -> None:
    schedule = FeeSchedule(
        effective_from=date(2026, 4, 1),
        brokerage_rate=Decimal("0.005"),
        brokerage_cap_per_order=Decimal("20"),
    )
    res = compute_position_size(
        _section3_input(
            equity=Decimal("1000000.00"),
            cash_available=Decimal("10000.00"),
            risk_fraction=Decimal("0.10"),
            exposure_cap_fraction=Decimal("1.00"),
            fee_schedule=schedule,
        )
    )

    assert res.q_cash == 39
    assert res.q_final == 39
    assert res.binding_constraint == "cash"
    assert res.total_cash_required <= Decimal("10000.00")
    next_cost = Decimal("40") * Decimal("250.00") + estimate_order_fees(
        Side.BUY, 40, Decimal("250.00"), schedule
    )
    assert next_cost > Decimal("10000.00")


def test_nse_gst_excludes_stt_and_stamp_duty() -> None:
    schedule = FeeSchedule(
        effective_from=date(2026, 4, 1),
        brokerage_rate=Decimal("0.01"),
        brokerage_cap_per_order=Decimal("0"),
        stt_buy_rate=Decimal("0.10"),
        stamp_duty_buy_rate=Decimal("0.05"),
        exchange_rate=Decimal("0.001"),
        sebi_rate=Decimal("0.0005"),
        gst_rate=Decimal("0.18"),
        dp_charge_per_sell=Decimal("15.93"),
    )
    # Turnover = 10,000; GST base = 100 + 10 + 5 = 115 -> GST = 20.70.
    # STT = 1,000, Stamp = 500 -> total = 1,635.70 (would be 1,905.70 if STT/stamp taxed).
    buy_fee = estimate_order_fees(Side.BUY, 100, Decimal("100.00"), schedule)
    assert buy_fee == Decimal("1635.70")

    # Zero STT/stamp on a clean brokerage-only baseline confirms GST is on brokerage+exch+SEBI only.
    zero_sched = DEFAULT_NSE_DELIVERY_FEES.model_copy(
        update={
            "stt_buy_rate": Decimal("0"),
            "stamp_duty_buy_rate": Decimal("0"),
        }
    )
    assert estimate_order_fees(Side.BUY, 100, Decimal("100.00"), zero_sched) == Decimal("0.36")


def test_dp_charge_applies_only_on_positive_sell() -> None:
    assert estimate_order_fees(Side.BUY, 0, Decimal("250.00")) == ZERO
    assert estimate_order_fees(Side.SELL, 0, Decimal("250.00")) == ZERO

    no_tax = FeeSchedule(
        effective_from=date(2026, 4, 1),
        stt_buy_rate=Decimal("0"),
        stt_sell_rate=Decimal("0"),
        stamp_duty_buy_rate=Decimal("0"),
        exchange_rate=Decimal("0"),
        sebi_rate=Decimal("0"),
        dp_charge_per_sell=Decimal("15.93"),
    )
    assert estimate_order_fees(Side.BUY, 10, Decimal("250.00"), no_tax) == ZERO
    assert estimate_order_fees(Side.SELL, 10, Decimal("250.00"), no_tax) == Decimal("15.93")


def test_slippage_and_doubled_friction() -> None:
    assert apply_slippage(Side.BUY, Decimal("250.00")) > Decimal("250.00")
    assert apply_slippage(Side.SELL, Decimal("250.00")) < Decimal("250.00")
    assert apply_slippage(Side.SELL, Decimal("10.00")) < Decimal("10.00")

    doubled = doubled_friction(DEFAULT_NSE_DELIVERY_FEES)
    assert doubled.gst_rate == DEFAULT_NSE_DELIVERY_FEES.gst_rate
    assert doubled.dp_charge_per_sell == DEFAULT_NSE_DELIVERY_FEES.dp_charge_per_sell * 2
    assert doubled.slippage_bps == DEFAULT_NSE_DELIVERY_FEES.slippage_bps * 2

    base_rt = estimate_round_trip_cost(40, Decimal("250.00"), Decimal("250.00"))
    dbl_rt = estimate_round_trip_cost(40, Decimal("250.00"), Decimal("250.00"), doubled)
    assert abs(dbl_rt - base_rt * 2) <= Decimal("0.01")


@pytest.mark.parametrize(
    "overrides",
    [
        {"equity": Decimal("0")},
        {"equity": Decimal("-100")},
        {"equity": Decimal("NaN")},
        {"price_cap": Decimal("0")},
        {"price_cap": Decimal("Infinity")},
        {"stop_price": Decimal("0")},
        {"stop_price": Decimal("250.00")},
        {"stop_price": Decimal("260.00")},
        {"cash_available": Decimal("-1")},
        {"round_trip_friction_per_share": Decimal("-0.01")},
        {"risk_fraction": Decimal("0")},
        {"risk_fraction": Decimal("1.01")},
        {"exposure_cap_fraction": Decimal("0")},
        {"exposure_cap_fraction": Decimal("1.5")},
    ],
)
def test_sizing_rejects_invalid_inputs(overrides: dict[str, object]) -> None:
    # Pydantic rejects NaN/Infinity while building the input; the sizer rejects the rest.
    with pytest.raises((ValidationError, PydanticValidationError)):
        compute_position_size(_section3_input(**overrides))


def test_fee_rejects_negative_inputs() -> None:
    with pytest.raises(ValidationError):
        estimate_order_fees(Side.BUY, -1, Decimal("100.00"))
    with pytest.raises(ValidationError):
        estimate_order_fees(Side.SELL, 1, Decimal("-1.00"))
    with pytest.raises(ValidationError):
        apply_slippage(Side.BUY, Decimal("NaN"))


def test_hard_vetoes_and_explicit_caps() -> None:
    dup = compute_position_size(_section3_input(has_duplicate_exposure=True))
    assert dup.q_final == 0
    assert dup.binding_constraint == "veto"
    assert "DUPLICATE_EXPOSURE" in dup.veto_reasons

    daily = compute_position_size(_section3_input(daily_loss_pct=Decimal("0.02")))
    assert daily.q_final == 0
    assert "DAILY_LOSS_LIMIT" in daily.veto_reasons

    dd = compute_position_size(_section3_input(drawdown_pct=Decimal("0.11")))
    assert dd.q_final == 0
    assert "MAX_DRAWDOWN_LIMIT" in dd.veto_reasons

    sector = compute_position_size(
        _section3_input(
            sector_exposure_current=Decimal("15000.00"),
            sector_exposure_cap=Decimal("20000.00"),
        )
    )
    assert sector.q_final == 0
    assert "SECTOR_EXPOSURE_CAP" in sector.veto_reasons

    liq = compute_position_size(_section3_input(liquidity_cap_shares=12))
    assert liq.q_final == 12
    assert liq.binding_constraint == "liquidity"

    port = compute_position_size(_section3_input(portfolio_cap_shares=8))
    assert port.q_final == 8
    assert port.binding_constraint == "portfolio"

    zero_exp = compute_position_size(_section3_input(current_symbol_exposure=Decimal("10000.00")))
    assert zero_exp.q_final == 0
    assert zero_exp.binding_constraint == "veto"
    assert "ZERO_QUANTITY" in zero_exp.veto_reasons


def test_gap_and_historical_vector_stress() -> None:
    gap = gap_shock_impact(40, Decimal("250.00"), Decimal("230.00"), Decimal("1.00"))
    assert gap.loss_per_share == Decimal("21.00")
    assert gap.total_loss == Decimal("840.00")

    vectors = [[-0.05, 0.0], [-0.02, -0.01], [0.03, 0.02], [-0.01, -0.04]]
    hist = historical_vector_stress(
        [("AAA", 40, Decimal("250.00")), ("BBB", 20, Decimal("500.00"))],
        vectors,
    )
    assert hist.scenario_pnls == [
        Decimal("-500.00"),
        Decimal("-300.00"),
        Decimal("500.00"),
        Decimal("-500.00"),
    ]
    assert hist.worst_loss == Decimal("500.00")
    assert hist.p95_loss == Decimal("500.00")

    with pytest.raises(ValidationError):
        historical_vector_stress([("AAA", 10, Decimal("100.00"))], [[-0.01, 0.02]])


def test_metrics_calibration_and_bootstrap_reproducibility() -> None:
    ec = equity_curve_metrics([0.10, -0.20, 0.05], risk_free_annual=0.06, sessions_per_year=252)
    assert ec["n_sessions"] == 3.0
    assert math.isclose(ec["total_return"], 1.10 * 0.80 * 1.05 - 1.0, rel_tol=1e-9)
    assert math.isclose(ec["max_drawdown"], 0.20, rel_tol=1e-9)
    assert math.isfinite(ec["sharpe"])

    flat = equity_curve_metrics([0.0, 0.0, 0.0])
    assert flat["sharpe"] == 0.0
    assert flat["max_drawdown"] == 0.0

    assert math.isclose(brier_score([1, 0, 1, 0], [0.8, 0.2, 0.6, 0.4]), 0.10, rel_tol=1e-9)
    bins = reliability_bins([0, 0, 1, 1], [0.1, 0.2, 0.8, 1.0], n_bins=5)
    assert sum(int(b["count"]) for b in bins) == 4
    assert bins[0]["empirical_rate"] == 0.0
    assert bins[-1]["empirical_rate"] == 1.0

    diff = [0.002, 0.001, 0.003, -0.001, 0.004, 0.002, 0.001, 0.003, 0.000, 0.002]
    boot1 = paired_moving_block_bootstrap(diff, block_length=3, n_boot=300, seed=7, ci=0.95)
    boot2 = paired_moving_block_bootstrap(diff, block_length=3, n_boot=300, seed=7, ci=0.95)
    assert boot1 == boot2
    assert boot1["ci_low"] <= boot1["mean_diff"] <= boot1["ci_high"]
    assert boot1["n_obs"] == len(diff)
    assert boot1["seed"] == 7
    assert boot1["ci_level"] == 0.95


def _dec(lo: str, hi: str, places: int = 2) -> st.SearchStrategy[Decimal]:
    return st.decimals(
        min_value=lo, max_value=hi, places=places, allow_nan=False, allow_infinity=False
    )


@settings(max_examples=120, deadline=None)
@given(
    equity=_dec("1000", "10000000"),
    cash=_dec("0", "10000000"),
    risk_fraction=_dec("0.001", "0.20", places=4),
    price_cap=_dec("10", "50000"),
    stop_ratio=_dec("0.50", "0.99"),
    friction=_dec("0", "50"),
    exposure_cap=_dec("0.01", "1.00"),
    brokerage_rate=_dec("0", "0.01", places=4),
)
def test_property_sizing_never_violates_caps_or_fees(
    equity: Decimal,
    cash: Decimal,
    risk_fraction: Decimal,
    price_cap: Decimal,
    stop_ratio: Decimal,
    friction: Decimal,
    exposure_cap: Decimal,
    brokerage_rate: Decimal,
) -> None:
    stop_price = round_paise(price_cap * stop_ratio)
    if stop_price >= price_cap or stop_price <= 0:
        return
    schedule = DEFAULT_NSE_DELIVERY_FEES.model_copy(
        update={"brokerage_rate": brokerage_rate, "brokerage_cap_per_order": Decimal("20")}
    )
    res = compute_position_size(
        SizingInput(
            equity=equity,
            cash_available=cash,
            risk_fraction=risk_fraction,
            price_cap=price_cap,
            stop_price=stop_price,
            round_trip_friction_per_share=friction,
            exposure_cap_fraction=exposure_cap,
            fee_schedule=schedule,
        )
    )
    assert res.q_final >= 0
    per_share_risk = price_cap - stop_price + friction
    assert Decimal(res.q_final) * per_share_risk <= equity * risk_fraction
    assert Decimal(res.q_final) * price_cap <= equity * exposure_cap
    assert Decimal(res.q_final) * price_cap + res.estimated_entry_fees <= cash
