"""Hold the top-ranked stocks, trading at the next open with Indian delivery costs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from deskpilot.contracts import Side, ValidationError
from deskpilot.math.fees import DEFAULT_NSE_DELIVERY_FEES, FeeSchedule
from deskpilot.study.data import Panel
from deskpilot.study.factors import MONTH

STUDY_FEES = DEFAULT_NSE_DELIVERY_FEES.model_copy(update={"slippage_bps": Decimal("10")})
FEE_RESERVE = 0.005  # Budget held back so an order plus its fees never overdraws the account.


@dataclass(frozen=True)
class Policy:
    """Portfolio rules, fixed before the test period was touched."""

    holdings: int = 20
    keep_rank: int = 40  # A holding stays until it ranks worse than this, which limits trading.
    every: int = MONTH
    capital_inr: float = 1_000_000.0
    fees: FeeSchedule | None = STUDY_FEES  # None trades for free.
    vanished_haircut: float = 0.0  # Extra loss on shares that stopped trading while held.


@dataclass(frozen=True)
class Market:
    """Prices as a trader meets them; a share that did not trade keeps its last close."""

    fill: np.ndarray
    raw_fill: np.ndarray  # Unadjusted price, which decides how many whole shares money buys.
    mark: np.ndarray
    tradable: np.ndarray
    last_traded: np.ndarray

    @classmethod
    def of(cls, panel: Panel, *, same_close: bool = False) -> Market:
        """`same_close` fills at the very close the signal used: impossible, for the bias lab."""
        mark = pd.DataFrame(panel.close.astype(np.float64)).ffill().to_numpy()
        raw_close = pd.DataFrame(panel.raw_close.astype(np.float64)).ffill().to_numpy()
        traded = np.isfinite(panel.open)
        with np.errstate(invalid="ignore"):
            # One price all day means the share was locked at its circuit limit: nobody fills.
            tradable = traded & (panel.high > panel.low)
        rows = np.arange(len(mark))[:, None]
        last_traded = np.maximum.accumulate(np.where(traded, rows, -1), axis=0)
        fill = np.where(traded, panel.open, mark)
        if same_close:
            fill, tradable = np.roll(mark, 1, axis=0), np.roll(tradable, 1, axis=0)
            raw_close = np.roll(raw_close, 1, axis=0)
            return cls(fill, raw_close, mark, tradable, last_traded)
        return cls(fill, fill * raw_close / mark, mark, tradable, last_traded)


@dataclass(frozen=True)
class Run:
    first_row: int
    equity: np.ndarray  # Closing value per session, starting on `first_row`.
    returns: np.ndarray
    traded_inr: float  # Purchases plus sales.
    costs_inr: float  # Fees plus slippage.
    orders: int
    unfilled: int
    vanished: int
    invested: float  # Average share of the account held in stocks.
    held: list[np.ndarray]  # Column numbers held after each rebalance.

    @property
    def turnover(self) -> float:
        """How many times the whole portfolio was replaced (one-way)."""
        return self.traded_inr / 2 / float(self.equity.mean())


def order_fees(notional: np.ndarray, side: Side, schedule: FeeSchedule) -> np.ndarray:
    """Vectorised `estimate_order_fees`, without rounding to paise."""
    brokerage = notional * float(schedule.brokerage_rate)
    if schedule.brokerage_cap_per_order > 0:
        brokerage = np.minimum(brokerage, float(schedule.brokerage_cap_per_order))
    taxed = brokerage + notional * float(schedule.exchange_rate + schedule.sebi_rate)
    fees = taxed * (1 + float(schedule.gst_rate))
    if side is Side.BUY:
        return np.asarray(
            fees + notional * float(schedule.stt_buy_rate + schedule.stamp_duty_buy_rate)
        )
    return np.asarray(
        fees
        + notional * float(schedule.stt_sell_rate)
        + (notional > 0) * float(schedule.dp_charge_per_sell)
    )


def signal_rows(first: int, last: int, every: int = MONTH) -> np.ndarray:
    """Rows whose close decides a rebalance; each needs one later session to trade on."""
    return np.arange(first, last, every)


def simulate(
    market: Market,
    score: np.ndarray,
    signals: Sequence[int] | np.ndarray,
    last_row: int,
    policy: Policy = Policy(),
    *,
    invest: np.ndarray | None = None,
) -> Run:
    """Trade the ranking. `invest[row]` false means hold cash until the next rebalance."""
    if len(signals) == 0 or signals[-1] >= last_row:
        raise ValidationError("Every rebalance needs at least one later session.")
    slip = float(policy.fees.slippage_bps) / 10_000 if policy.fees else 0.0

    def fees(notional: np.ndarray, side: Side) -> float:
        return float(order_fees(notional, side, policy.fees).sum()) if policy.fees else 0.0

    first = int(signals[0]) + 1
    trade_rows = [int(s) + 1 for s in signals] + [last_row + 1]
    equity = np.empty(last_row + 1 - first)
    in_stocks = np.empty_like(equity)
    cash = policy.capital_inr
    names, units = np.empty(0, dtype=int), np.empty(0)
    traded = costs = 0.0
    orders = unfilled = vanished = 0
    held: list[np.ndarray] = []

    for signal, now, until in zip(signals, trade_rows, trade_rows[1:], strict=False):
        price, can_trade = market.fill[now], market.tradable[now]
        values = score[signal]
        known = int(np.isfinite(values).sum()) if invest is None or invest[signal] else 0
        order = np.argsort(-np.where(np.isfinite(values), values, -np.inf), kind="stable")[:known]
        rank = np.full(len(values), len(values))
        rank[order] = np.arange(known)

        # A share that has not traded for a month is written off at its last price.
        gone = now - market.last_traded[now, names] >= MONTH
        leaving = (rank[names] >= policy.keep_rank) & ~gone
        selling = leaving & can_trade[names]
        sale = units[selling] * price[names[selling]]
        cash += float(sale.sum()) * (1 - slip) - fees(sale * (1 - slip), Side.SELL)
        cash += float((units[gone] * price[names[gone]]).sum()) * (1 - policy.vanished_haircut)
        costs += float(sale.sum()) * slip + fees(sale * (1 - slip), Side.SELL)
        vanished += int(gone.sum())
        unfilled += int((leaving & ~selling).sum())
        names, units = names[~(selling | gone)], units[~(selling | gone)]

        slots = policy.holdings - len(names)
        wanted = order[: policy.holdings + len(names)]
        wanted = wanted[~np.isin(wanted, names)][: max(0, slots)]
        buying = wanted[can_trade[wanted]]
        unfilled += len(wanted) - len(buying)
        bought = np.empty(0)
        if len(buying):
            worth = cash + float((units * price[names]).sum())
            budget = min(worth / policy.holdings, cash / slots) * (1 - FEE_RESERVE)
            paid = market.raw_fill[now, buying] * (1 + slip)
            shares = np.floor(budget / paid)
            buying, paid, shares = buying[shares > 0], paid[shares > 0], shares[shares > 0]
            bought = shares * paid
            cash -= float(bought.sum()) + fees(bought, Side.BUY)
            costs += float(bought.sum()) * slip / (1 + slip) + fees(bought, Side.BUY)
            names = np.concatenate([names, buying])
            units = np.concatenate([units, bought / (1 + slip) / price[buying]])
        traded += float(sale.sum() + bought.sum())
        orders += int(selling.sum()) + len(bought)
        held.append(names)

        stocks = market.mark[now:until][:, names] @ units
        in_stocks[now - first : until - first] = stocks
        equity[now - first : until - first] = cash + stocks

    before = np.concatenate([[policy.capital_inr], equity[:-1]])
    return Run(
        first_row=first,
        equity=equity,
        returns=equity / before - 1,
        traded_inr=traded,
        costs_inr=costs,
        orders=orders,
        unfilled=unfilled,
        vanished=vanished,
        invested=float((in_stocks / equity).mean()),
        held=held,
    )


def equal_weight_returns(
    market: Market, mask: np.ndarray, signals: Sequence[int] | np.ndarray, last_row: int
) -> np.ndarray:
    """Daily returns of owning the whole universe equally, reset every month at no cost.

    Free trading makes this a harder benchmark than any fund could actually deliver.
    """
    trade_rows = [int(s) + 1 for s in signals] + [last_row + 1]
    level, levels = 1.0, [np.ones(1)]
    for signal, now, until in zip(signals, trade_rows, trade_rows[1:], strict=False):
        names = np.flatnonzero(mask[signal] & market.tradable[now])
        start = market.fill[now, names]
        levels.append(level * (market.mark[now:until][:, names] / start).mean(axis=1))
        if until <= last_row:
            level *= float((market.fill[until, names] / start).mean())
    path = np.concatenate(levels)
    return np.asarray(path[1:] / path[:-1] - 1)
