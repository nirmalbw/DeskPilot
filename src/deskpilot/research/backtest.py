"""Event-driven next-session opening-limit backtester for long-only NSE cash equities."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

from deskpilot.contracts import ZERO, FrozenModel, Side, ValidationError, round_paise
from deskpilot.math.fees import (
    DEFAULT_NSE_DELIVERY_FEES,
    FeeSchedule,
    apply_slippage,
    estimate_order_fees,
)
from deskpilot.math.metrics import equity_curve_metrics
from deskpilot.math.sizing import SizingInput, compute_position_size

_DISCLOSURE = (
    "Daily-bar simulated paper backtest; cannot resolve intraday high/low ordering. "
    "Synthetic results are not live market returns."
)


class TradeRecord(FrozenModel):
    symbol: str
    entry_date: str
    exit_date: str
    exit_reason: str
    quantity: int
    entry_price: Decimal
    exit_price: Decimal
    entry_fees: Decimal
    exit_fees: Decimal
    dividends_received: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal


class EquityPoint(FrozenModel):
    session_date: str
    cash: Decimal
    market_value: Decimal
    equity: Decimal
    drawdown: float
    gross_exposure: Decimal


class BacktestResult(FrozenModel):
    equity_curve: list[EquityPoint]
    daily_returns: list[float]
    trades: list[TradeRecord]
    reconciliation_error: Decimal
    turnover: Decimal
    avg_exposure_fraction: float
    fill_rate: float
    skipped_entries: int
    candidate_count: int
    metrics: dict[str, float]
    disclosure: str = _DISCLOSURE


@dataclass(frozen=True)
class _Bar:
    open_raw: Decimal
    high_raw: Decimal
    low_raw: Decimal
    close_raw: Decimal
    split_ratio: Decimal
    dividend_inr: Decimal


@dataclass(frozen=True)
class _PendingOrder:
    symbol: str
    model_prob: float
    price_cap: Decimal
    stop_price: Decimal
    friction_per_share: Decimal
    gap_shock_price: Decimal | None


@dataclass
class _Position:
    symbol: str
    entry_date: str
    qty: int
    entry_price: Decimal
    cost_basis: Decimal
    entry_fees: Decimal
    stop_price: Decimal
    max_exit_idx: int
    dividends_received: Decimal = ZERO


def _default_friction_per_share(
    price_cap: Decimal,
    stop_price: Decimal,
    schedule: FeeSchedule,
    *,
    ref_qty: int = 40,
) -> Decimal:
    qty = max(1, ref_qty)
    slipped_buy = apply_slippage(Side.BUY, price_cap, schedule)
    slipped_sell = apply_slippage(Side.SELL, stop_price, schedule)
    buy_slip = slipped_buy - price_cap
    sell_slip = stop_price - slipped_sell
    buy_fee = estimate_order_fees(Side.BUY, qty, slipped_buy, schedule) / Decimal(qty)
    sell_fee = estimate_order_fees(Side.SELL, qty, slipped_sell, schedule) / Decimal(qty)
    return round_paise(max(ZERO, buy_slip + sell_slip + buy_fee + sell_fee))


def _close_position(
    pos: _Position,
    exit_date: str,
    exit_price: Decimal,
    exit_reason: str,
    fee_schedule: FeeSchedule,
) -> tuple[TradeRecord, Decimal, Decimal, Decimal]:
    exit_notional = round_paise(Decimal(pos.qty) * exit_price)
    exit_fees = estimate_order_fees(Side.SELL, pos.qty, exit_price, fee_schedule)
    gross_pnl = round_paise(exit_notional - pos.cost_basis)
    net_pnl = round_paise(gross_pnl - pos.entry_fees - exit_fees + pos.dividends_received)
    cash_delta = round_paise(exit_notional - exit_fees)
    rec = TradeRecord(
        symbol=pos.symbol,
        entry_date=pos.entry_date,
        exit_date=exit_date,
        exit_reason=exit_reason,
        quantity=pos.qty,
        entry_price=pos.entry_price,
        exit_price=exit_price,
        entry_fees=pos.entry_fees,
        exit_fees=exit_fees,
        dividends_received=pos.dividends_received,
        gross_pnl=gross_pnl,
        net_pnl=net_pnl,
    )
    return rec, cash_delta, net_pnl, exit_notional


def run_portfolio_backtest(
    bars_df: pd.DataFrame,
    candidates_df: pd.DataFrame,
    *,
    starting_cash: Decimal = Decimal("100000.00"),
    fee_schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
    risk_fraction: Decimal = Decimal("0.005"),
    exposure_cap_fraction: Decimal = Decimal("0.10"),
    holding_sessions: int = 5,
) -> BacktestResult:
    """Run a shared-portfolio opening-limit backtest sized via `compute_position_size`."""
    if bars_df.empty:
        raise ValidationError("bars_df must not be empty.")
    if starting_cash <= 0 or holding_sessions < 1:
        raise ValidationError("starting_cash must be positive and holding_sessions >= 1.")

    required_cand = ("symbol", "session_date", "model_prob", "price_cap", "stop_price")
    missing = [c for c in required_cand if c not in candidates_df.columns]
    if missing:
        raise ValidationError(f"candidates_df missing required columns: {missing}")

    dates = sorted(bars_df["session_date"].astype(str).unique().tolist())
    bar_map: dict[tuple[str, str], _Bar] = {}
    for row in bars_df.itertuples(index=False):
        bar_map[(str(row.session_date), str(row.symbol))] = _Bar(
            open_raw=Decimal(str(row.open_raw)),
            high_raw=Decimal(str(row.high_raw)),
            low_raw=Decimal(str(row.low_raw)),
            close_raw=Decimal(str(row.close_raw)),
            split_ratio=Decimal(str(getattr(row, "split_ratio", 1.0))),
            dividend_inr=Decimal(str(getattr(row, "dividend_inr", 0.0))),
        )

    candidates_by_date: dict[str, list[_PendingOrder]] = {}
    pre_skipped = 0
    for row in candidates_df.itertuples(index=False):
        if pd.isna(row.price_cap) or pd.isna(row.stop_price) or pd.isna(row.model_prob):
            pre_skipped += 1
            continue
        raw_cap = Decimal(str(row.price_cap))
        raw_stop = Decimal(str(row.stop_price))
        if not raw_cap.is_finite() or not raw_stop.is_finite():
            pre_skipped += 1
            continue
        price_cap = round_paise(raw_cap)
        stop_price = round_paise(raw_stop)
        raw_fric = getattr(row, "round_trip_friction_per_share", None)
        friction = (
            round_paise(Decimal(str(raw_fric)))
            if raw_fric is not None and not pd.isna(raw_fric)
            else _default_friction_per_share(price_cap, stop_price, fee_schedule)
        )
        raw_gap = getattr(row, "gap_shock_price", None)
        gap_px = (
            round_paise(Decimal(str(raw_gap)))
            if raw_gap is not None and not pd.isna(raw_gap)
            else None
        )
        ds = str(row.session_date)
        candidates_by_date.setdefault(ds, []).append(
            _PendingOrder(
                symbol=str(row.symbol),
                model_prob=float(row.model_prob),
                price_cap=price_cap,
                stop_price=stop_price,
                friction_per_share=friction,
                gap_shock_price=gap_px,
            )
        )

    cash = round_paise(starting_cash)
    realized_pnl = ZERO
    total_traded_notional = ZERO
    prior_equity = cash
    prev_equity = cash
    peak_equity = cash
    max_recon_error = ZERO
    positions: dict[str, _Position] = {}
    last_close: dict[str, Decimal] = {}
    pending_orders: list[_PendingOrder] = []
    trades: list[TradeRecord] = []
    equity_curve: list[EquityPoint] = []
    daily_returns: list[float] = []
    exposure_fractions: list[float] = []
    candidate_count = pre_skipped
    filled_entries = 0
    skipped_entries = pre_skipped

    symbols_present = sorted(bars_df["symbol"].astype(str).unique().tolist())

    for idx, ds in enumerate(dates):
        # 1. Corporate actions on overnight holdings.
        for pos in positions.values():
            bar = bar_map.get((ds, pos.symbol))
            if bar is None:
                continue
            if bar.split_ratio != 1 and bar.split_ratio > 0:
                pos.qty = max(1, int(round(Decimal(pos.qty) * bar.split_ratio)))
                pos.entry_price = round_paise(pos.entry_price / bar.split_ratio)
                pos.stop_price = round_paise(pos.stop_price / bar.split_ratio)
            if bar.dividend_inr > 0:
                div_cash = round_paise(Decimal(pos.qty) * bar.dividend_inr)
                cash = round_paise(cash + div_cash)
                pos.dividends_received = round_paise(pos.dividends_received + div_cash)

        # 2. Opening exits (time exit at t+6 open or gap-down open <= stop_price).
        for sym in list(positions):
            pos = positions[sym]
            bar = bar_map.get((ds, sym))
            if bar is None:
                continue
            reason: str | None = None
            if idx >= pos.max_exit_idx:
                reason = "time_exit"
            elif bar.open_raw <= pos.stop_price:
                reason = "stop_gap"
            if reason is not None:
                exit_px = apply_slippage(Side.SELL, bar.open_raw, fee_schedule)
                rec, cash_delta, net_pnl, exit_notional = _close_position(
                    pos, ds, exit_px, reason, fee_schedule
                )
                cash = round_paise(cash + cash_delta)
                realized_pnl = round_paise(realized_pnl + net_pnl)
                total_traded_notional = round_paise(total_traded_notional + exit_notional)
                trades.append(rec)
                del positions[sym]

        # 3. Opening-only limit entries ordered deterministically by (-model_prob, symbol).
        for order in sorted(pending_orders, key=lambda o: (-o.model_prob, o.symbol)):
            candidate_count += 1
            bar = bar_map.get((ds, order.symbol))
            if bar is None or order.stop_price <= 0 or order.stop_price >= order.price_cap:
                skipped_entries += 1
                continue
            slipped_open = apply_slippage(Side.BUY, bar.open_raw, fee_schedule)
            if slipped_open > order.price_cap or bar.open_raw <= order.stop_price:
                skipped_entries += 1
                continue
            daily_loss_pct = (
                max(ZERO, (prior_equity - prev_equity) / prior_equity) if prior_equity > 0 else ZERO
            )
            drawdown_pct = (
                max(ZERO, (peak_equity - prev_equity) / peak_equity) if peak_equity > 0 else ZERO
            )
            sizing = compute_position_size(
                SizingInput(
                    equity=prev_equity,
                    cash_available=cash,
                    risk_fraction=risk_fraction,
                    price_cap=order.price_cap,
                    stop_price=order.stop_price,
                    round_trip_friction_per_share=order.friction_per_share,
                    exposure_cap_fraction=exposure_cap_fraction,
                    gap_shock_price=order.gap_shock_price,
                    daily_loss_pct=daily_loss_pct,
                    drawdown_pct=drawdown_pct,
                    has_duplicate_exposure=order.symbol in positions,
                    fee_schedule=fee_schedule,
                )
            )
            if sizing.veto_reasons or sizing.q_final <= 0:
                skipped_entries += 1
                continue

            entry_notional = round_paise(Decimal(sizing.q_final) * slipped_open)
            entry_fees = estimate_order_fees(Side.BUY, sizing.q_final, slipped_open, fee_schedule)
            total_debit = round_paise(entry_notional + entry_fees)
            if total_debit > cash:
                skipped_entries += 1
                continue
            cash = round_paise(cash - total_debit)
            total_traded_notional = round_paise(total_traded_notional + entry_notional)
            positions[order.symbol] = _Position(
                symbol=order.symbol,
                entry_date=ds,
                qty=sizing.q_final,
                entry_price=slipped_open,
                cost_basis=entry_notional,
                entry_fees=entry_fees,
                stop_price=order.stop_price,
                max_exit_idx=idx + holding_sessions,
            )
            filled_entries += 1

        # 4. Conservative intraday stop checks (cannot fund same-morning opening entries).
        for sym in list(positions):
            pos = positions[sym]
            bar = bar_map.get((ds, sym))
            if bar is None:
                continue
            if bar.low_raw <= pos.stop_price:
                exit_px = apply_slippage(Side.SELL, pos.stop_price, fee_schedule)
                rec, cash_delta, net_pnl, exit_notional = _close_position(
                    pos, ds, exit_px, "stop_intraday", fee_schedule
                )
                cash = round_paise(cash + cash_delta)
                realized_pnl = round_paise(realized_pnl + net_pnl)
                total_traded_notional = round_paise(total_traded_notional + exit_notional)
                trades.append(rec)
                del positions[sym]

        # 5. End-of-day mark-to-market and ledger reconciliation.
        for sym in symbols_present:
            bar = bar_map.get((ds, sym))
            if bar is not None:
                last_close[sym] = bar.close_raw

        market_value = round_paise(
            sum((Decimal(p.qty) * last_close[p.symbol] for p in positions.values()), ZERO)
        )
        unrealized_pnl = round_paise(
            sum(
                (
                    Decimal(p.qty) * last_close[p.symbol]
                    - p.cost_basis
                    - p.entry_fees
                    + p.dividends_received
                    for p in positions.values()
                ),
                ZERO,
            )
        )
        equity = round_paise(cash + market_value)
        computed_equity = round_paise(starting_cash + realized_pnl + unrealized_pnl)
        max_recon_error = max(max_recon_error, abs(computed_equity - equity))

        daily_ret = float((equity - prev_equity) / prev_equity) if prev_equity > 0 else 0.0
        daily_returns.append(daily_ret)
        peak_equity = max(peak_equity, equity)
        drawdown = float((peak_equity - equity) / peak_equity) if peak_equity > 0 else 0.0
        exposure_fractions.append(float(market_value / equity) if equity > 0 else 0.0)
        equity_curve.append(
            EquityPoint(
                session_date=ds,
                cash=cash,
                market_value=market_value,
                equity=equity,
                drawdown=drawdown,
                gross_exposure=market_value,
            )
        )
        prior_equity = prev_equity
        prev_equity = equity
        pending_orders = candidates_by_date.get(ds, [])

    # Report open end-of-sample positions transparently without altering cash reconciliation.
    final_date = dates[-1]
    for pos in positions.values():
        mark_px = last_close[pos.symbol]
        gross = round_paise(Decimal(pos.qty) * mark_px - pos.cost_basis)
        net = round_paise(gross - pos.entry_fees + pos.dividends_received)
        trades.append(
            TradeRecord(
                symbol=pos.symbol,
                entry_date=pos.entry_date,
                exit_date=final_date,
                exit_reason="unresolved_eod",
                quantity=pos.qty,
                entry_price=pos.entry_price,
                exit_price=mark_px,
                entry_fees=pos.entry_fees,
                exit_fees=ZERO,
                dividends_received=pos.dividends_received,
                gross_pnl=gross,
                net_pnl=net,
            )
        )

    turnover = round_paise(total_traded_notional / starting_cash)
    avg_exposure = sum(exposure_fractions) / len(exposure_fractions) if exposure_fractions else 0.0
    fill_rate = filled_entries / candidate_count if candidate_count > 0 else 0.0

    return BacktestResult(
        equity_curve=equity_curve,
        daily_returns=daily_returns,
        trades=trades,
        reconciliation_error=max_recon_error,
        turnover=turnover,
        avg_exposure_fraction=avg_exposure,
        fill_rate=fill_rate,
        skipped_entries=skipped_entries,
        candidate_count=candidate_count,
        metrics=equity_curve_metrics(daily_returns),
    )
