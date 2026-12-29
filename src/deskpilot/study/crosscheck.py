"""Second-source checks: benchmark indices, and how well the panel agrees with Upstox prices."""

from __future__ import annotations

import gzip
import json
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote

import httpx
import numpy as np
import pandas as pd

from deskpilot.contracts import DeskPilotError
from deskpilot.research.live_data import INSTRUMENTS_URL
from deskpilot.study.data import Panel

HISTORY_URL = "https://api.upstox.com/v3/historical-candle"
INDICES = {"nifty50": "NSE_INDEX|Nifty 50", "nifty500": "NSE_INDEX|Nifty 500"}
WORKERS = 6
REQUEST_SPACING_S = 0.14  # Upstox allows 500 requests a minute; this makes at most 430.
RATE_LIMIT_WAITS_S = (15, 30, 30)
AGREE_WITHIN = 0.005  # Upstox rounds adjusted prices, so tiny differences are expected.


_pace = threading.Lock()


def _get_json(client: httpx.Client, url: str) -> Any:
    for wait in (*RATE_LIMIT_WAITS_S, None):
        with _pace:
            time.sleep(REQUEST_SPACING_S)
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            raise DeskPilotError(f"Price history request failed ({type(exc).__name__}).") from None
        if response.status_code != 429 or wait is None:
            break
        time.sleep(wait)
    if response.status_code != 200:
        raise DeskPilotError(f"Price history request failed (HTTP {response.status_code}).")
    if url.endswith(".gz"):
        return json.loads(gzip.decompress(response.content))
    return response.json()


def fetch_closes(client: httpx.Client, key: str, first: str, last: str) -> pd.Series:
    """Daily closes between two dates; Upstox serves at most ten years per request."""
    closes: dict[str, float] = {}
    for year in range(int(first[:4]), int(last[:4]) + 1, 9):
        start, end = max(first, f"{year}-01-01"), min(last, f"{year + 8}-12-31")
        data = _get_json(client, f"{HISTORY_URL}/{quote(key, safe='')}/days/1/{end}/{start}")
        closes |= {str(c[0])[:10]: float(c[4]) for c in (data.get("data") or {}).get("candles", [])}
    return pd.Series(closes, dtype=float).sort_index()


def fetch_indices(first: str, last: str) -> pd.DataFrame:
    with httpx.Client(timeout=30.0) as client:
        return pd.DataFrame({n: fetch_closes(client, k, first, last) for n, k in INDICES.items()})


def compare_with_upstox(
    panel: Panel, symbols: Sequence[str], *, first: str = "2010-01-01"
) -> dict[str, Any]:
    """Compare daily returns for `symbols` and list every large disagreement."""
    with httpx.Client(timeout=30.0) as client:
        listed = {
            str(r["trading_symbol"]): str(r["instrument_key"])
            for r in _get_json(client, INSTRUMENTS_URL)
            if r.get("segment") == "NSE_EQ" and r.get("instrument_type") in ("EQ", "BE")
        }
        names = [s for s in symbols if s in listed]
        with ThreadPoolExecutor(WORKERS) as pool:
            series = list(
                pool.map(lambda s: fetch_closes(client, listed[s], first, panel.dates[-1]), names)
            )
    compared = agreed = 0
    large: list[dict[str, Any]] = []
    for name, theirs in zip(names, series, strict=True):
        ours = pd.Series(panel.close[:, panel.symbols.index(name)], index=panel.dates).dropna()
        both = pd.DataFrame({"ours": ours, "theirs": theirs}).dropna()
        moves = both.pct_change().iloc[1:]
        difference = moves["ours"] - moves["theirs"]
        compared += len(difference)
        agreed += int((difference.abs() <= AGREE_WITHIN).sum())
        for date, value in difference[difference.abs() > 0.05].items():
            large.append(
                {
                    "symbol": name,
                    "date": str(date),
                    "ours": round(float(moves.at[date, "ours"]), 4),
                    "upstox": round(float(moves.at[date, "theirs"]), 4),
                    "difference": round(float(value), 4),
                }
            )
    return {
        "companies_compared": len(names),
        "daily_returns_compared": compared,
        "agree_within_half_a_percent": round(agreed / max(1, compared), 6),
        "disagree_by_over_five_percent": len(large),
        "largest_disagreements": sorted(large, key=lambda r: -abs(r["difference"])),
    }


def sample_survivors(panel: Panel, count: int, seed: int = 42) -> list[str]:
    """Randomly pick companies that still trade and have a long history to compare."""
    alive = np.isfinite(panel.close[-5:]).any(axis=0) & (
        np.isfinite(panel.close).sum(axis=0) > 1000
    )
    pool = [s for s, ok in zip(panel.symbols, alive, strict=True) if ok]
    chosen = np.random.default_rng(seed).choice(pool, size=min(count, len(pool)), replace=False)
    return sorted(chosen.tolist())
