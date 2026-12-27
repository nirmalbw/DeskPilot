"""Deterministic synthetic daily NSE equity bar generator for pipeline testing."""

from __future__ import annotations

import hashlib
import math
import random
from datetime import date, timedelta

import pandas as pd

from deskpilot.contracts import ValidationError

_SECTORS = ("BANKING", "IT", "AUTO", "PHARMA", "ENERGY", "FMCG")
_SOURCE = "synthetic_fixture"
_SYNTHETIC_WARNING = (
    "Synthetic bars are for reproducible pipeline testing only — "
    "never present synthetic returns as market returns."
)


def _df_sha256(df: pd.DataFrame) -> str:
    payload = df.to_csv(index=False, lineterminator="\n").encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _trading_dates(start: date, n_sessions: int) -> list[str]:
    dates: list[str] = []
    cur = start
    while len(dates) < n_sessions:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += timedelta(days=1)
    return dates


def generate_synthetic_bars(
    seed: int = 42,
    n_symbols: int = 6,
    n_sessions: int = 260,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Generate deterministic synthetic bars, benchmark series, and SHA-256 manifest."""
    if n_symbols < 1 or n_sessions < 10:
        raise ValidationError("n_symbols must be >= 1 and n_sessions must be >= 10.")

    rng = random.Random(seed)
    dates = _trading_dates(date(2025, 1, 1), n_sessions)

    bench_rows: list[dict[str, object]] = []
    bench_rets: list[float] = []
    bench_close = 1000.0
    for idx, ds in enumerate(dates):
        regime = 0.0008 if (idx // 45) % 2 == 0 else -0.0003
        ret = regime + rng.gauss(0.0, 0.009)
        bench_rets.append(ret)
        open_px = round(bench_close * (1.0 + rng.gauss(0.0, 0.002)), 2)
        close_px = round(max(1.0, bench_close * math.exp(ret)), 2)
        high_px = round(max(open_px, close_px) * (1.0 + abs(rng.gauss(0.0, 0.004))), 2)
        low_px = round(max(0.05, min(open_px, close_px) * (1.0 - abs(rng.gauss(0.0, 0.004)))), 2)
        bench_rows.append(
            {
                "symbol": "NIFTY-SYN",
                "session_date": ds,
                "as_of_utc": f"{ds}T10:00:00+00:00",
                "available_at_utc": f"{ds}T10:05:00+00:00",
                "open_raw": open_px,
                "high_raw": high_px,
                "low_raw": low_px,
                "close_raw": close_px,
                "volume_raw": int(10_000_000 + rng.randint(0, 3_000_000)),
                "adj_factor": 1.0,
                "source": _SOURCE,
            }
        )
        bench_close = close_px

    split_idx = n_sessions // 2
    div_idx = (n_sessions * 2) // 3
    div_sym_idx = 1 if n_symbols > 1 else 0
    if div_sym_idx == 0 and div_idx == split_idx:
        div_idx = min(n_sessions - 1, split_idx + 1)

    corporate_actions: list[dict[str, object]] = []
    bar_rows: list[dict[str, object]] = []

    for sym_idx in range(n_symbols):
        symbol = f"SYNTH{sym_idx + 1:02d}"
        masked = f"SYN_{sym_idx + 1:03d}"
        sector = _SECTORS[sym_idx % len(_SECTORS)]
        beta = 0.7 + 0.15 * sym_idx
        price = round(200.0 + sym_idx * 120.0 + rng.uniform(-20.0, 20.0), 2)
        base_vol = 200_000 + sym_idx * 80_000
        vol_mult = 1.0
        sym_rows: list[dict[str, object]] = []

        for idx, ds in enumerate(dates):
            split_ratio = 1.0
            dividend_inr = 0.0
            if sym_idx == 0 and idx == split_idx:
                split_ratio = 2.0
                price = round(price / 2.0, 2)
                vol_mult *= 2.0
                corporate_actions.append(
                    {
                        "symbol": symbol,
                        "session_date": ds,
                        "type": "split",
                        "split_ratio": split_ratio,
                        "dividend_inr": 0.0,
                    }
                )
            if sym_idx == div_sym_idx and idx == div_idx:
                dividend_inr = 5.0
                price = round(max(1.0, price - dividend_inr), 2)
                corporate_actions.append(
                    {
                        "symbol": symbol,
                        "session_date": ds,
                        "type": "dividend",
                        "split_ratio": 1.0,
                        "dividend_inr": dividend_inr,
                    }
                )

            gap = rng.choice((-0.035, -0.025, 0.025, 0.035)) if rng.random() < 0.04 else 0.0
            regime = 0.0012 if ((idx // 35) + sym_idx) % 2 == 0 else -0.0005
            intraday = regime + beta * bench_rets[idx] + rng.gauss(0.0, 0.012)
            open_px = round(max(1.0, price * (1.0 + gap + rng.gauss(0.0, 0.003))), 2)
            close_px = round(max(1.0, open_px * math.exp(intraday)), 2)
            high_px = round(max(open_px, close_px) * (1.0 + abs(rng.gauss(0.0, 0.006))), 2)
            low_px = round(
                max(0.05, min(open_px, close_px) * (1.0 - abs(rng.gauss(0.0, 0.006)))), 2
            )
            volume = max(1_000, int(base_vol * vol_mult * math.exp(rng.gauss(0.0, 0.25))))
            is_delisted = bool(
                n_symbols >= 3 and sym_idx == n_symbols - 1 and idx == n_sessions - 1
            )

            sym_rows.append(
                {
                    "symbol": symbol,
                    "masked_symbol": masked,
                    "sector": sector,
                    "session_date": ds,
                    "as_of_utc": f"{ds}T10:00:00+00:00",
                    "available_at_utc": f"{ds}T10:05:00+00:00",
                    "open_raw": open_px,
                    "high_raw": high_px,
                    "low_raw": low_px,
                    "close_raw": close_px,
                    "volume_raw": volume,
                    "adj_factor": 1.0,
                    "split_ratio": split_ratio,
                    "dividend_inr": dividend_inr,
                    "is_delisted": is_delisted,
                    "source": _SOURCE,
                }
            )
            price = close_px

        # Full-history reference adj_factor (backward cumulative split/dividend factor).
        cum = 1.0
        for i in range(len(sym_rows) - 1, -1, -1):
            sym_rows[i]["adj_factor"] = round(cum, 8)
            if i > 0:
                sr = float(str(sym_rows[i]["split_ratio"]))
                div = float(str(sym_rows[i]["dividend_inr"]))
                if sr != 1.0 and sr > 0.0:
                    cum /= sr
                if div > 0.0:
                    prev_c = float(str(sym_rows[i - 1]["close_raw"]))
                    if prev_c > 0.0:
                        cum *= max(0.01, (prev_c - div) / prev_c)
        bar_rows.extend(sym_rows)

    bars_df = pd.DataFrame(bar_rows).sort_values(["session_date", "symbol"]).reset_index(drop=True)
    benchmark_df = pd.DataFrame(bench_rows).sort_values("session_date").reset_index(drop=True)
    manifest: dict[str, object] = {
        "dataset_name": "deskpilot_synthetic_nse_daily",
        "is_synthetic": True,
        "warning": _SYNTHETIC_WARNING,
        "seed": seed,
        "n_symbols": n_symbols,
        "n_sessions": n_sessions,
        "date_start": dates[0],
        "date_end": dates[-1],
        "row_count": len(bars_df),
        "sha256": _df_sha256(bars_df),
        "benchmark_sha256": _df_sha256(benchmark_df),
        "survivorship_note": (
            "Synthetic fixed cohort with explicit is_delisted flag on terminal session; "
            "not a survivorship-free NSE historical universe."
        ),
        "corporate_actions": corporate_actions,
    }
    return bars_df, benchmark_df, manifest
