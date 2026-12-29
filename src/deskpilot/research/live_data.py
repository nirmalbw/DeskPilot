"""Real NSE daily history (Upstox public endpoints, no login) and the trend entry rule.

Rule: buy only while the Nifty 50 and the stock are above their 200-day averages and the
stock is up over 126 sessions; sell once it closes below its 200-day average.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import pandas as pd

from deskpilot.contracts import IST, DeskPilotError, FrozenModel, ValidationError
from deskpilot.research.data import validate_bars_df
from deskpilot.research.features import FEATURE_COLS, compute_features

INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
HISTORY_URL = "https://api.upstox.com/v2/historical-candle"
NIFTY_KEY = "NSE_INDEX|Nifty 50"
HISTORY_DAYS = 420
TREND_SESSIONS = 200
MOMENTUM_SESSIONS = 126
MIN_SESSIONS = TREND_SESSIONS
MAX_STALE_DAYS = 7


class TrendSignal(FrozenModel):
    """Trend rule result and evidence for one symbol at the last completed session."""

    symbol: str
    masked_symbol: str
    session_date: str
    in_uptrend: bool
    can_buy: bool
    score: float
    last_close: float
    atr_inr: float
    adv_20d_shares: int
    features: dict[str, float]
    bars: list[dict[str, float | str]]


def _get(client: httpx.Client, url: str) -> httpx.Response:
    try:
        response = client.get(url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise DeskPilotError(f"Market history request failed ({type(exc).__name__}).") from None
    return response


def load_instrument_keys(client: httpx.Client, symbols: Sequence[str]) -> dict[str, str]:
    """Map NSE equity symbols to Upstox instrument keys using the current instrument file."""
    rows = json.loads(gzip.decompress(_get(client, INSTRUMENTS_URL).content))
    wanted = set(symbols)
    keys = {
        str(r["trading_symbol"]): str(r["instrument_key"])
        for r in rows
        if r.get("segment") == "NSE_EQ"
        and r.get("instrument_type") == "EQ"
        and r.get("trading_symbol") in wanted
    }
    missing = sorted(wanted - keys.keys())
    if missing:
        raise ValidationError(f"Not NSE equity symbols: {', '.join(missing)}")
    return keys


def fetch_daily_candles(client: httpx.Client, key: str, today: date) -> list[list[Any]]:
    """Completed daily candles, oldest first; today's unfinished candle is excluded."""
    start = today - timedelta(days=HISTORY_DAYS)
    data = _get(client, f"{HISTORY_URL}/{quote(key, safe='')}/day/{today}/{start}").json()
    candles = data.get("data", {}).get("candles") or []
    done = [c for c in candles if str(c[0])[:10] < today.isoformat()]
    return sorted(done, key=lambda c: str(c[0]))


def _bars_frame(symbol: str, masked: str, candles: list[list[Any]]) -> pd.DataFrame:
    dates = [str(c[0])[:10] for c in candles]
    # NSE closes at 15:30 IST = 10:00 UTC.
    stamps = [f"{d}T10:00:00+00:00" for d in dates]
    return pd.DataFrame(
        {
            "symbol": symbol,
            "masked_symbol": masked,
            "sector": "NSE",
            "session_date": dates,
            "as_of_utc": stamps,
            "available_at_utc": stamps,
            "open_raw": [float(c[1]) for c in candles],
            "high_raw": [float(c[2]) for c in candles],
            "low_raw": [float(c[3]) for c in candles],
            "close_raw": [float(c[4]) for c in candles],
            "volume_raw": [float(c[5]) for c in candles],
            # shortcut: dividends are not in this feed, so ex-dividend drops look like losses.
            "adj_factor": 1.0,
            "split_ratio": 1.0,
            "dividend_inr": 0.0,
            "is_delisted": False,
            "source": "upstox_public_daily",
        }
    )


def build_signals(bars: pd.DataFrame, bench: pd.DataFrame) -> list[TrendSignal]:
    """Apply the trend rule at the latest completed session, strongest trend first."""
    validate_bars_df(bars)
    features = compute_features(bars, bench)
    index_close = bench.sort_values("session_date")["close_raw"].astype(float)
    market_gap = float(index_close.iloc[-1] / index_close.tail(TREND_SESSIONS).mean() - 1)
    latest_session = str(bars["session_date"].max())

    out: list[TrendSignal] = []
    for symbol, group in features.groupby("symbol", sort=True):
        rows = group.sort_values("session_date")
        last = rows.iloc[-1]
        close = rows["close_raw"].astype(float)
        volatility = float(rows["vol_20d"].tail(63).mean())
        values = last[[*FEATURE_COLS, "atr_14_inr"]]
        # Skip suspended or incomplete symbols instead of deciding from stale data.
        if (
            str(last["session_date"]) != latest_session
            or len(rows) < MIN_SESSIONS
            or bool(values.isna().any())
            or not volatility > 0
        ):
            continue
        last_close = float(close.iloc[-1])
        average = float(close.tail(TREND_SESSIONS).mean())
        momentum = last_close / float(close.iloc[-1 - MOMENTUM_SESSIONS]) - 1
        history = bars[bars["symbol"] == symbol].sort_values("session_date")
        out.append(
            TrendSignal(
                symbol=str(symbol),
                masked_symbol=str(last["masked_symbol"]),
                session_date=latest_session,
                in_uptrend=last_close > average,
                can_buy=market_gap > 0 and last_close > average and momentum > 0,
                score=round(momentum / volatility, 4),
                last_close=last_close,
                atr_inr=float(values["atr_14_inr"]),
                adv_20d_shares=int(history["volume_raw"].tail(20).mean()),
                features={
                    **{name: round(float(values[name]), 4) for name in FEATURE_COLS},
                    "mom_126d": round(momentum, 4),
                    "price_vs_200d_average": round(last_close / average - 1, 4),
                    "nifty_vs_200d_average": round(market_gap, 4),
                },
                bars=[
                    {
                        "date": str(b.session_date),
                        "open": float(b.open_raw),
                        "high": float(b.high_raw),
                        "low": float(b.low_raw),
                        "close": float(b.close_raw),
                        "volume": float(b.volume_raw),
                    }
                    for b in history.tail(30).itertuples()
                ],
            )
        )
    return sorted(out, key=lambda s: s.score, reverse=True)


def load_signals(
    symbols: Sequence[str],
    *,
    now: datetime,
    transport: httpx.BaseTransport | None = None,
) -> list[TrendSignal]:
    """Download real history for the watchlist and return trend signals, strongest first."""
    today = now.astimezone(IST).date()
    with httpx.Client(timeout=30.0, transport=transport, follow_redirects=False) as client:
        keys = load_instrument_keys(client, symbols)
        jobs = [NIFTY_KEY, *(keys[s] for s in symbols)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            series = list(pool.map(lambda key: fetch_daily_candles(client, key, today), jobs))
    if any(len(candles) < MIN_SESSIONS for candles in series):
        raise DeskPilotError("Market history is incomplete.")
    if today - date.fromisoformat(str(series[0][-1][0])[:10]) > timedelta(days=MAX_STALE_DAYS):
        raise DeskPilotError("Market history is out of date.")
    bench = _bars_frame("NIFTY50", "IDX_001", series[0])
    frames = [
        _bars_frame(symbol, f"NSE_{i:03d}", candles)
        for i, (symbol, candles) in enumerate(zip(symbols, series[1:], strict=True), start=1)
    ]
    return build_signals(pd.concat(frames, ignore_index=True), bench)
