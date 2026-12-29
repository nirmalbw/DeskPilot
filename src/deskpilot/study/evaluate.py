"""Judge a ranking honestly: after costs, against luck, and beside the usual backtest mistakes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from deskpilot.contracts import ValidationError
from deskpilot.math.fees import doubled_friction
from deskpilot.math.metrics import equity_curve_metrics, paired_moving_block_bootstrap
from deskpilot.study import model
from deskpilot.study.factors import MIN_SESSIONS, MONTH, SIGNALS, WEEK, YEAR, signal_cube
from deskpilot.study.simulate import (
    STUDY_FEES,
    Market,
    Policy,
    Run,
    equal_weight_returns,
    signal_rows,
    simulate,
)

RISK_FREE = 0.06  # Rough Indian treasury-bill yield, used for Sharpe ratios and alpha.
RANDOM_PORTFOLIOS = 1000
TREND_SESSIONS = 200
QUARTER_WEEKS = 13
THREE_YEARS = 36  # Rebalances.
BOOTSTRAPS = 5000
SEED = 42


def sessions_per_year(dates: Sequence[str]) -> float:
    """Measured, not assumed: this archive has about 246 sessions a year, not the usual 252."""
    days = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    return (len(dates) - 1) / (days / 365.25)


def yearly_return(returns: np.ndarray, per_year: float) -> float:
    return round(float(np.prod(1 + returns) ** (per_year / len(returns)) - 1), 5)


def summary(returns: np.ndarray, per_year: float) -> dict[str, float]:
    spread = float(np.std(returns, ddof=1) * np.sqrt(per_year))
    curve = equity_curve_metrics(returns.tolist())
    return {
        "yearly_return": yearly_return(returns, per_year),
        "volatility": round(spread, 5),
        "sharpe": round((float(np.mean(returns)) * per_year - RISK_FREE) / spread, 3),
        "worst_drop": round(curve["max_drawdown"], 5),
        "growth_of_1": round(1 + curve["total_return"], 4),
    }


def by_year(dates: Sequence[str], returns: np.ndarray) -> dict[str, float]:
    grown = pd.Series(1 + returns).groupby([d[:4] for d in dates]).prod() - 1
    return {str(year): round(float(value), 5) for year, value in grown.items()}


def interval(values: np.ndarray, block: int) -> tuple[float, float, float]:
    """Mean with a 95% range. Resampling whole blocks respects dependence between neighbours."""
    b = paired_moving_block_bootstrap(
        values.tolist(), block_length=block, n_boot=BOOTSTRAPS, seed=SEED
    )
    return float(b["mean_diff"]), float(b["ci_low"]), float(b["ci_high"])


def _verdict(low: float, high: float) -> str:
    return "better" if low > 0 else "worse" if high < 0 else "unclear"


def growth_gap(ours: np.ndarray, theirs: np.ndarray, per_year: float) -> dict[str, Any]:
    """How much faster money grew per year, compounded, than in the benchmark."""
    mean, low, high = interval(np.log1p(ours) - np.log1p(theirs), MONTH)
    gap, low, high = (round(float(np.expm1(v * per_year)), 5) for v in (mean, low, high))
    return {"yearly_gap": gap, "low": low, "high": high, "verdict": _verdict(low, high)}


def market_adjusted(ours: np.ndarray, market: np.ndarray, per_year: float) -> dict[str, Any]:
    """Return left after accounting for market exposure (alpha).

    A cautious portfolio lags in a rising market even when its picks are good, so this asks what
    remains once the same exposure is bought through the average stock plus treasury bills.
    """
    beta = float(np.cov(ours, market)[0, 1] / np.var(market, ddof=1))
    extra = ours - beta * market - (1 - beta) * RISK_FREE / per_year
    gap, low, high = (round(v * per_year, 5) for v in interval(extra, MONTH))
    return {
        "beta": round(beta, 3),
        "yearly_gap": gap,
        "low": low,
        "high": high,
        "verdict": _verdict(low, high),
    }


def random_portfolios(
    market: Market,
    mask: np.ndarray,
    signals: np.ndarray,
    last_row: int,
    holdings: int,
    per_year: float,
) -> np.ndarray:
    """Yearly returns of portfolios that pick `holdings` stocks blindly each month, cost-free."""
    rng = np.random.default_rng(SEED)
    growth = np.ones(RANDOM_PORTFOLIOS)
    trade_rows = [int(s) + 1 for s in signals] + [last_row + 1]
    for signal, now, until in zip(signals, trade_rows, trade_rows[1:], strict=False):
        names = np.flatnonzero(mask[signal] & market.tradable[now])
        end = market.fill[until] if until <= last_row else market.mark[last_row]
        gain = end[names] / market.fill[now, names]
        draw = rng.random((RANDOM_PORTFOLIOS, len(names)))
        growth *= gain[np.argpartition(draw, holdings, axis=1)[:, :holdings]].mean(axis=1)
    return np.asarray(growth ** (per_year / (last_row + 1 - trade_rows[0])) - 1)


def ranking_quality(
    features: model.Features, score: np.ndarray, first: str, last: str
) -> dict[str, Any]:
    """Does a higher score mean a higher return next month? Measured weekly on every stock."""
    samples = model.make_samples(features, model.training_rows(features.panel, first, last))
    usable = features.mask & np.isfinite(features.forward)
    rows = np.unique(samples.row)
    ic = model.rank_ic(score[rows][usable[rows]], samples)
    mean, low, high = interval(ic, QUARTER_WEEKS)
    years = np.array([features.panel.dates[r][:4] for r in rows])
    tenths = np.zeros((len(rows), 10))
    for i, row in enumerate(rows):
        here = usable[row]
        ahead = features.forward[row, here]
        place = np.argsort(np.argsort(score[row, here], kind="stable"), kind="stable")
        tenth = place * 10 // len(place)
        tenths[i] = np.bincount(tenth, ahead, 10) / np.bincount(tenth, minlength=10) - ahead.mean()
    return {
        "mean_ic": round(mean, 5),
        "low": round(low, 5),
        "high": round(high, 5),
        "verdict": _verdict(low, high),
        "share_of_weeks_positive": round(float((ic > 0).mean()), 4),
        "weeks": len(rows),
        "by_year": {str(y): round(float(ic[years == y].mean()), 5) for y in np.unique(years)},
        "month_ahead_gap_by_tenth": [round(float(v), 5) for v in tenths.mean(axis=0)],
    }


def volatility_payoff(features: model.Features, first: str, last: str) -> list[float]:
    """Average month-ahead return of each fifth of the universe, from calmest to wildest."""
    rows = model.training_rows(features.panel, first, last)
    usable = features.mask & np.isfinite(features.forward)
    rank = features.cube[:, :, list(SIGNALS).index("volatility_1y")]
    monthly = []
    for row in rows:
        here = usable[row]
        fifth = np.minimum(((rank[row, here] + 0.5) * 5).astype(int), 4)
        ahead = np.bincount(fifth, features.forward[row, here], 5)
        monthly.append(ahead / np.bincount(fifth, minlength=5))
    return [round(float(v), 5) for v in np.mean(monthly, axis=0)]


def _todays_list(features: model.Features) -> model.Features:
    """The classic mistake: test on the stocks that are large now, as if known at the start."""
    panel = features.panel
    traded = np.isfinite(panel.close)
    sessions = pd.DataFrame(traded).rolling(YEAR, min_periods=1).sum().to_numpy()
    mask = features.mask[-1] & (sessions >= MIN_SESSIONS) & traded
    return model.Features(panel, mask, signal_cube(panel, mask), features.forward)


def bias_lab(
    features: model.Features,
    todays: model.Features,
    name: str,
    ranker: model.Ranker,
    signals: np.ndarray,
    honest: Run,
    per_year: float,
) -> list[dict[str, Any]]:
    """Repeat the same test while making one common mistake at a time, then all of them.

    `todays` holds the same prices, but only for the companies that are large at the end.
    """
    panel, last_row = features.panel, len(features.panel.dates) - 1
    market, peeking = Market.of(panel), Market.of(panel, same_close=True)
    survivors = features.mask & np.isfinite(panel.close[-MONTH:]).any(axis=0)
    score = model.score(ranker, features)
    peeked = model.score(model.fit(features, name, last=panel.dates[-1]), features)
    all_wrong = model.score(model.fit(todays, name, last=panel.dates[-1]), todays)
    free = Policy(fees=None)

    def attempt(
        key: str,
        values: np.ndarray,
        mask: np.ndarray,
        prices: Market = market,
        policy: Policy = Policy(),
    ) -> dict[str, Any]:
        run = simulate(prices, values, signals, last_row, policy)
        average = equal_weight_returns(prices, mask, signals, last_row)
        return {
            "key": key,
            "yearly_return": yearly_return(run.returns, per_year),
            "average_yearly_return": yearly_return(average, per_year),
        }

    rows = [
        attempt("honest", score, features.mask),
        attempt("no_costs", score, features.mask, policy=free),
        attempt("same_close", score, features.mask, peeking),
        attempt("survivors_only", np.where(survivors, score, np.nan), survivors),
        attempt("trained_on_test_years", peeked, features.mask),
        attempt("todays_list", model.score(ranker, todays), todays.mask),
        attempt("all_mistakes", all_wrong, todays.mask, peeking, free),
    ]
    if rows[0]["yearly_return"] != yearly_return(honest.returns, per_year):
        raise ValidationError("The bias lab must start from the reported result.")
    return rows


def bias_ladder(
    todays: model.Features,
    really_large: np.ndarray,
    name: str,
    ranker: model.Ranker,
    signals: np.ndarray,
    per_year: float,
    train_last: str,
) -> list[dict[str, Any]]:
    """The same mistakes piled up one after another, each step keeping all earlier ones.

    `really_large` is the true company list of each date, which shows how much hindsight helped.
    """
    panel, last_row = todays.panel, len(todays.panel.dates) - 1

    def attempt(key: str, ranker: model.Ranker, wrong_price: bool = False) -> dict[str, Any]:
        market = Market.of(panel, same_close=wrong_price)
        rules = Policy(fees=None) if wrong_price else Policy()
        run = simulate(market, model.score(ranker, todays), signals, last_row, rules)
        early = list(zip(signals, run.held, strict=True))[:THREE_YEARS]
        known = [really_large[row, names].mean() for row, names in early if len(names)]
        return {
            "key": key,
            "yearly_return": yearly_return(run.returns, per_year),
            "early_picks_not_yet_large": round(1 - float(np.mean(known)), 4),
        }

    peeked = model.fit(todays, name, last=panel.dates[-1])
    return [
        attempt("test_on_todays_list", ranker),
        attempt("train_on_todays_list", model.fit(todays, name, last=train_last)),
        attempt("train_on_test_years", peeked),
        attempt("free_trades_at_signal_price", peeked, wrong_price=True),
    ]


def evaluate(
    features: model.Features, name: str, *, train_last: str, test_first: str, indices: pd.DataFrame
) -> dict[str, Any]:
    """Everything the report shows, for a model that has seen nothing after `train_last`."""
    panel = features.panel
    if train_last >= test_first:
        raise ValidationError("The test period must start after training ends.")
    # The first decision uses the last close before the test period and trades at its first open.
    start, last_row = panel.index_of(test_first) - 1, len(panel.dates) - 1
    signals = signal_rows(start, last_row)
    dates = panel.dates[start + 1 :]
    per_year = sessions_per_year(panel.dates[start:])
    market, policy = Market.of(panel), Policy()
    ranker = model.fit(features, name, last=train_last)
    score = model.score(ranker, features)
    rule = model.score(model.MomentumRule(), features)

    ours = simulate(market, score, signals, last_row, policy)
    momentum = simulate(market, rule, signals, last_row, policy)
    average = equal_weight_returns(market, features.mask, signals, last_row)
    level = indices.reindex(panel.dates).ffill()
    index_returns = {
        str(n): level[n].pct_change(fill_method=None).to_numpy()[start + 1 :] for n in level
    }

    def rerun(values: np.ndarray, rules: Policy = policy, **kwargs: Any) -> np.ndarray:
        return simulate(market, values, signals, last_row, rules, **kwargs).returns

    def variant(key: str, returns: np.ndarray) -> dict[str, Any]:
        return {"key": key} | summary(returns, per_year)

    broad = level["nifty500"]
    rising = (broad > broad.rolling(TREND_SESSIONS).mean()).to_numpy()
    years = range(int(test_first[:4]), int(panel.dates[-1][:4]) + 1)
    retrained = model.score_retrained_yearly(features, name, years)

    def start_days(values: np.ndarray) -> dict[str, float]:
        """Starting on another day changes every trade; luck should not decide the result."""
        gaps = []
        for shift in range(policy.every):
            moved = signal_rows(start + shift, last_row)
            run = simulate(market, values, moved, last_row, policy)
            same = equal_weight_returns(market, features.mask, moved, last_row)
            gaps.append(yearly_return(run.returns, per_year) - yearly_return(same, per_year))
        return {
            "tried": len(gaps),
            "ahead_min": round(min(gaps), 5),
            "ahead_median": round(float(np.median(gaps)), 5),
            "ahead_max": round(max(gaps), 5),
            "share_ahead": round(float(np.mean(np.array(gaps) > 0)), 4),
        }

    calm = features.cube[:, :, list(SIGNALS).index("volatility_1y")]
    calmer_than = [
        0.5 - float(np.nanmean(calm[row, names]))
        for row, names in zip(signals, ours.held, strict=True)
    ]

    before_costs = yearly_return(rerun(score, replace(policy, fees=None)), per_year)
    luck = random_portfolios(market, features.mask, signals, last_row, policy.holdings, per_year)
    counts, edges = np.histogram(luck, bins=30)

    todays = _todays_list(features)
    series = {"model": ours.returns, "average": average} | index_returns
    grown = {k: np.concatenate([[1.0], np.cumprod(1 + v)]) for k, v in series.items()}
    shown = sorted({*range(0, len(dates) + 1, WEEK), len(dates)})
    ever = features.mask[start:].any(axis=0)
    weights = getattr(ranker, "coef_", None)
    return {
        "period": {
            "trained_until": train_last,
            "first": dates[0],
            "last": dates[-1],
            "sessions": len(dates),
            "companies": int(ever.sum()),
            "companies_no_longer_trading": int(
                (ever & ~np.isfinite(panel.close[-MONTH:]).any(axis=0)).sum()
            ),
        },
        "ranking_test": ranking_quality(features, score, test_first, panel.dates[-1]),
        "money_test": growth_gap(ours.returns, average, per_year),
        "versus_nifty50": growth_gap(ours.returns, index_returns["nifty50"], per_year),
        "market_adjusted": market_adjusted(ours.returns, average, per_year),
        "momentum_ranking_test": ranking_quality(features, rule, test_first, panel.dates[-1]),
        "results": {k: summary(v, per_year) for k, v in series.items()},
        "by_year": {k: by_year(dates, v) for k, v in series.items()},
        "trading": {
            "rebalances": len(signals),
            "orders": ours.orders,
            "unfilled_orders": ours.unfilled,
            "written_off_holdings": ours.vanished,
            "yearly_turnover": round(ours.turnover * per_year / len(dates), 3),
            "costs_inr": round(ours.costs_inr),
            "share_invested": round(ours.invested, 4),
            "start_value_inr": round(policy.capital_inr),
            "final_value_inr": round(float(ours.equity[-1])),
        },
        "luck": {
            "portfolios": len(luck),
            "model_before_costs": before_costs,
            "share_beaten": round(float((luck < before_costs).mean()), 4),
            "median": round(float(np.median(luck)), 5),
            "bin_edges": [round(float(e), 5) for e in edges],
            "bin_counts": counts.tolist(),
        },
        "start_day": start_days(score),
        "robustness": [
            variant("as_designed", ours.returns),
            variant(
                "double_costs", rerun(score, replace(policy, fees=doubled_friction(STUDY_FEES)))
            ),
            variant("vanished_worth_nothing", rerun(score, replace(policy, vanished_haircut=1.0))),
            variant("ten_holdings", rerun(score, replace(policy, holdings=10, keep_rank=20))),
            variant("forty_holdings", rerun(score, replace(policy, holdings=40, keep_rank=80))),
            variant("retrained_every_year", rerun(retrained)),
            variant("cash_in_downtrends", rerun(score, invest=rising)),
            variant("momentum_rule", momentum.returns),
        ],
        "bias_lab": bias_lab(features, todays, name, ranker, signals, ours, per_year),
        # Added after the test years were opened, to explain the result. It chose nothing.
        "after_the_fact": {
            "month_ahead_return_calmest_to_wildest": {
                "training_years": volatility_payoff(features, model.TRAIN_START, train_last),
                "test_years": volatility_payoff(features, test_first, panel.dates[-1]),
            },
            "holdings_calmer_than": round(float(np.mean(calmer_than)), 4),
            "momentum_rule_versus_average": growth_gap(momentum.returns, average, per_year),
            "momentum_rule_start_day": start_days(rule),
            "bias_ladder": bias_ladder(
                todays, features.mask, name, ranker, signals, per_year, train_last
            ),
        },
        "weights": None
        if weights is None
        else {n: round(float(w), 6) for n, w in zip(SIGNALS, weights, strict=True)},
        "curve": {
            "dates": [panel.dates[start + i] for i in shown],
            **{k: [round(float(v[i]), 4) for i in shown] for k, v in grown.items()},
        },
    }
