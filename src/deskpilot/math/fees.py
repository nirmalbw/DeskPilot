"""Dated NSE cash-delivery fee schedule, slippage, and order cost estimation."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from deskpilot.contracts import PAISE, ZERO, FrozenModel, Side, ValidationError, round_paise

_BPS_DIVISOR = Decimal("10000")


class FeeSchedule(FrozenModel):
    effective_from: date
    brokerage_rate: Decimal = Decimal("0")
    brokerage_cap_per_order: Decimal = Decimal("0")
    stt_buy_rate: Decimal = Decimal("0.001")
    stt_sell_rate: Decimal = Decimal("0.001")
    stamp_duty_buy_rate: Decimal = Decimal("0.00015")
    exchange_rate: Decimal = Decimal("0.0000297")
    sebi_rate: Decimal = Decimal("0.000001")
    gst_rate: Decimal = Decimal("0.18")
    dp_charge_per_sell: Decimal = Decimal("15.93")  # Includes CDSL/DP GST.
    slippage_bps: Decimal = Decimal("5")


DEFAULT_NSE_DELIVERY_FEES = FeeSchedule(effective_from=date(2026, 4, 1))


def _require_non_negative(value: Decimal, name: str) -> Decimal:
    if not value.is_finite() or value < 0:
        raise ValidationError(f"{name} must be finite and non-negative.")
    return value


def doubled_friction(schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES) -> FeeSchedule:
    """Return a sensitivity schedule with 2x brokerage, statutory charges, DP, and slippage.

    `gst_rate` is intentionally kept unchanged so the GST component scales 2x with its base.
    """
    return schedule.model_copy(
        update={
            "brokerage_rate": schedule.brokerage_rate * 2,
            "brokerage_cap_per_order": schedule.brokerage_cap_per_order * 2,
            "stt_buy_rate": schedule.stt_buy_rate * 2,
            "stt_sell_rate": schedule.stt_sell_rate * 2,
            "stamp_duty_buy_rate": schedule.stamp_duty_buy_rate * 2,
            "exchange_rate": schedule.exchange_rate * 2,
            "sebi_rate": schedule.sebi_rate * 2,
            "dp_charge_per_sell": schedule.dp_charge_per_sell * 2,
            "slippage_bps": schedule.slippage_bps * 2,
        }
    )


def estimate_order_fees(
    side: Side,
    quantity: int,
    price: Decimal,
    schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
) -> Decimal:
    """Estimate single-leg NSE cash-delivery fees rounded half-up to paise.

    GST applies strictly to brokerage + exchange + SEBI (never STT or stamp duty).
    DP charge applies only on SELL orders with `quantity > 0`.
    """
    if quantity < 0:
        raise ValidationError("quantity must be non-negative.")
    _require_non_negative(price, "price")
    if quantity == 0:
        return ZERO

    turnover = Decimal(quantity) * price
    brokerage = turnover * schedule.brokerage_rate
    if schedule.brokerage_cap_per_order > 0:
        brokerage = min(brokerage, schedule.brokerage_cap_per_order)
    exchange_fee = turnover * schedule.exchange_rate
    sebi_fee = turnover * schedule.sebi_rate
    gst = (brokerage + exchange_fee + sebi_fee) * schedule.gst_rate

    if side is Side.BUY:
        stt = turnover * schedule.stt_buy_rate
        stamp_duty = turnover * schedule.stamp_duty_buy_rate
        dp = ZERO
    else:
        stt = turnover * schedule.stt_sell_rate
        stamp_duty = ZERO
        dp = schedule.dp_charge_per_sell

    return round_paise(brokerage + exchange_fee + sebi_fee + gst + stt + stamp_duty + dp)


def apply_slippage(
    side: Side,
    price: Decimal,
    schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
) -> Decimal:
    """Apply adverse slippage quantized to paise (BUY rounds up, SELL rounds down)."""
    _require_non_negative(price, "price")
    slip = schedule.slippage_bps / _BPS_DIVISOR
    if side is Side.BUY:
        return (price * (Decimal("1") + slip)).quantize(PAISE, rounding=ROUND_CEILING)
    return max(ZERO, (price * (Decimal("1") - slip)).quantize(PAISE, rounding=ROUND_FLOOR))


def estimate_round_trip_cost(
    quantity: int,
    buy_price: Decimal,
    sell_price: Decimal,
    schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
) -> Decimal:
    """Sum BUY + SELL fees at the supplied execution prices (pass slipped prices for slippage)."""
    buy_fees = estimate_order_fees(Side.BUY, quantity, buy_price, schedule)
    sell_fees = estimate_order_fees(Side.SELL, quantity, sell_price, schedule)
    return round_paise(buy_fees + sell_fees)
