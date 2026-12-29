"""Point-in-time universe, signals, and labels as dates-by-companies matrices.

Every signal on row `t` uses rows up to and including `t`. Only `forward_returns` looks ahead,
and only training and scoring code may touch it.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from deskpilot.study.data import LIQUIDITY_SESSIONS, Panel

UNIVERSE_SIZE = 200
MIN_PRICE_INR = 20.0  # Cheaper shares move in ticks too coarse for the assumed slippage.
MIN_SESSIONS = 240  # Of the last 252, so signals rest on a real trading history.
YEAR, HALF, QUARTER, MONTH, WEEK = 252, 126, 63, 21, 5
THREADS = 4  # pandas releases the GIL while rolling, so threads genuinely help here.

SIGNALS: dict[str, str] = {
    "momentum_12_1": "Return over the past year, skipping the latest month",
    "momentum_6_1": "Return over the past six months, skipping the latest month",
    "momentum_3_1": "Return over the past three months, skipping the latest month",
    "residual_momentum": "12-1 momentum not explained by the market, per unit of risk",
    "steady_gains": "Share of up days in the past six months",
    "return_1m": "Return over the past month",
    "return_1w": "Return over the past week",
    "overnight_1m": "Past month's return earned between close and open",
    "intraday_1m": "Past month's return earned between open and close",
    "near_52w_high": "Price relative to its 52-week high",
    "above_200d": "Price relative to its 200-day average",
    "volatility_1m": "Daily volatility over the past month",
    "volatility_1y": "Daily volatility over the past year",
    "beta_1y": "Sensitivity to the universe average over the past year",
    "best_day_1m": "Largest one-day gain in the past month",
    "skew_1y": "Asymmetry of daily returns over the past year",
    "range_1m": "Average daily high-low range over the past month",
    "traded_value": "Typical daily traded value",
    "value_trend": "Recent traded value relative to its one-year norm",
    "illiquidity": "Price move per rupee traded over the past quarter",
}


def _frame(matrix: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame(matrix.astype(np.float64, copy=False))


def universe_mask(panel: Panel, size: int = UNIVERSE_SIZE) -> np.ndarray:
    """The `size` most-traded ordinary shares on each date, judged only on past trading."""
    traded = _frame(panel.turnover)
    typical = traded.rolling(LIQUIDITY_SESSIONS, min_periods=QUARTER).median().to_numpy()
    sessions = _frame(np.isfinite(panel.close)).rolling(YEAR, min_periods=1).sum().to_numpy()
    with np.errstate(invalid="ignore"):
        eligible = (
            panel.normal
            & (panel.raw_close >= MIN_PRICE_INR)
            & (sessions >= MIN_SESSIONS)
            & np.isfinite(typical)
        )
    order = np.where(eligible, typical, -np.inf)
    mask = np.zeros_like(eligible)
    top = np.argsort(-order, axis=1, kind="stable")[:, :size]
    np.put_along_axis(mask, top, True, axis=1)
    return np.asarray(mask & eligible)


def rank_across(values: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Rank each row to [-0.5, 0.5] inside the universe. Unknown values sit in the middle."""
    inside = _frame(np.where(mask, values, np.nan))
    ranks = inside.rank(axis=1).to_numpy()
    count = np.isfinite(ranks).sum(axis=1, keepdims=True)
    scaled = (ranks - 1) / np.maximum(count - 1, 1) - 0.5
    return np.where(mask & ~np.isfinite(scaled), 0.0, scaled).astype(np.float32)


def signal_recipes(panel: Panel, mask: np.ndarray) -> dict[str, Callable[[], pd.DataFrame]]:
    """How to compute each signal, deferred so that several can run at once."""
    close = _frame(panel.close).ffill(limit=WEEK)
    open_, high, low = _frame(panel.open), _frame(panel.high), _frame(panel.low)
    turnover = _frame(panel.turnover)
    returns = close / close.shift(1) - 1
    overnight, intraday = np.log(open_ / close.shift(1)), np.log(close / open_)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # Early rows have no universe yet.
        market = pd.Series(np.nanmean(np.where(mask, returns.to_numpy(), np.nan), axis=1)).fillna(0)
    mean_product = returns.mul(market, axis=0).rolling(YEAR, min_periods=MIN_SESSIONS).mean()
    mean_return = returns.rolling(YEAR, min_periods=MIN_SESSIONS).mean()
    mean_market = market.rolling(YEAR).mean()
    covariance = mean_product - mean_return.mul(mean_market, axis=0)
    beta = covariance.div(market.rolling(YEAR).var(ddof=0), axis=0)

    volatility_1y = returns.rolling(YEAR, min_periods=MIN_SESSIONS).std()
    formation = YEAR - MONTH
    own = returns.rolling(formation, min_periods=formation - 12).sum().shift(MONTH)
    market_part = beta.mul(market.rolling(formation).sum().shift(MONTH), axis=0)

    def growth(recent: int, past: int) -> pd.DataFrame:
        return close.shift(recent) / close.shift(past) - 1

    def monthly(frame: pd.DataFrame) -> pd.core.window.rolling.Rolling:
        return frame.rolling(MONTH, min_periods=MONTH - 3)

    move_per_rupee = returns.abs() / turnover.where(turnover > 0)
    return {
        "momentum_12_1": lambda: growth(MONTH, YEAR),
        "momentum_6_1": lambda: growth(MONTH, HALF),
        "momentum_3_1": lambda: growth(MONTH, QUARTER),
        "residual_momentum": lambda: (own - market_part) / (volatility_1y * np.sqrt(formation)),
        "steady_gains": lambda: (returns > 0).astype(float).rolling(HALF, min_periods=HALF).mean(),
        "return_1m": lambda: growth(0, MONTH),
        "return_1w": lambda: growth(0, WEEK),
        "overnight_1m": lambda: monthly(overnight).sum(),
        "intraday_1m": lambda: monthly(intraday).sum(),
        "near_52w_high": lambda: close / high.rolling(YEAR, min_periods=MIN_SESSIONS).max(),
        "above_200d": lambda: close / close.rolling(200, min_periods=190).mean() - 1,
        "volatility_1m": lambda: monthly(returns).std(),
        "volatility_1y": lambda: volatility_1y,
        "beta_1y": lambda: beta,
        "best_day_1m": lambda: monthly(returns).max(),
        "skew_1y": lambda: returns.rolling(YEAR, min_periods=MIN_SESSIONS).skew(),
        "range_1m": lambda: monthly((high - low) / close).mean(),
        "traded_value": lambda: turnover.rolling(LIQUIDITY_SESSIONS, min_periods=QUARTER).median(),
        "value_trend": lambda: (
            monthly(turnover).median() / turnover.rolling(YEAR, min_periods=MIN_SESSIONS).median()
        ),
        "illiquidity": lambda: move_per_rupee.rolling(QUARTER, min_periods=50).mean(),
    }


def signal_cube(panel: Panel, mask: np.ndarray) -> np.ndarray:
    """Ranked signals shaped (dates, companies, signals); rows outside the universe are NaN."""
    recipes = signal_recipes(panel, mask)
    if recipes.keys() != SIGNALS.keys():
        raise AssertionError("SIGNALS must describe exactly the computed signals.")
    cube = np.empty((*mask.shape, len(recipes)), dtype=np.float32)

    def fill(item: tuple[int, Callable[[], pd.DataFrame]]) -> None:
        cube[:, :, item[0]] = rank_across(item[1]().to_numpy(), mask)

    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(fill, enumerate(recipes.values())))
    return cube


def forward_returns(panel: Panel, horizon: int = MONTH) -> np.ndarray:
    """Return from the next session's open to the open `horizon` sessions later.

    A company that stops trading is valued at its last close, so failures stay in the labels.
    """
    close = _frame(panel.close).ffill()
    # On a day without trading, the last close is the only price anyone could use.
    opens = _frame(panel.open).fillna(close).to_numpy()
    out = np.full(opens.shape, np.nan)
    entry, exit_ = opens[1:-horizon], opens[1 + horizon :]
    out[: len(exit_)] = exit_ / entry - 1
    tradable = np.zeros(opens.shape, dtype=bool)
    tradable[:-1] = np.isfinite(panel.open[1:])
    return np.where(tradable, out, np.nan)
