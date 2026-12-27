"""Leak-free daily technical features and raw-execution forward trade labeling."""

from __future__ import annotations

from decimal import Decimal

import numpy as np
import pandas as pd

from deskpilot.contracts import ZERO, Side, ValidationError
from deskpilot.math.fees import (
    DEFAULT_NSE_DELIVERY_FEES,
    FeeSchedule,
    apply_slippage,
    estimate_order_fees,
)
from deskpilot.research.data import adjust_ohlc_point_in_time

FEATURE_COLS = [
    "log_ret_1d",
    "mom_5d",
    "mom_20d",
    "mom_60d",
    "vol_20d",
    "atr_14",
    "vol_z_20d",
    "rel_strength_20d",
]


def compute_features(
    bars_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    *,
    cutoff_date: str | None = None,
    inject_lookahead_bug: bool = False,
) -> pd.DataFrame:
    """Compute leak-free daily features, filtering to `<= cutoff_date` before adjustments."""
    if bars_df.empty or benchmark_df.empty:
        raise ValidationError("bars_df and benchmark_df must not be empty.")

    bars = bars_df
    bench = benchmark_df
    if cutoff_date is not None:
        bars = bars[bars["session_date"].astype(str) <= cutoff_date]
        bench = bench[bench["session_date"].astype(str) <= cutoff_date]
        if bars.empty or bench.empty:
            raise ValidationError(f"No rows available on or before cutoff_date={cutoff_date}.")

    effective_cutoff = cutoff_date or str(bars["session_date"].max())
    adj = adjust_ohlc_point_in_time(bars, effective_cutoff)

    b = bench.sort_values("session_date").copy()
    b_close = b["close_raw"].astype(float)
    b["bench_mom_20d"] = b_close / b_close.shift(20) - 1.0
    adj = adj.merge(b[["session_date", "bench_mom_20d"]], on="session_date", how="left")

    frames: list[pd.DataFrame] = []
    for _, grp in adj.groupby("symbol", sort=True):
        g = grp.sort_values("session_date").copy()
        c = g["adj_close"].astype(float)
        h = g["adj_high"].astype(float)
        lo = g["adj_low"].astype(float)
        v = g["adj_volume"].astype(float)
        prev_c = c.shift(1)

        g["log_ret_1d"] = np.log((c / prev_c.where(prev_c > 0.0)).where(c > 0.0))
        if inject_lookahead_bug:
            g["mom_5d"] = c.shift(-1) / c.shift(5) - 1.0
        else:
            g["mom_5d"] = c / c.shift(5) - 1.0
        g["mom_20d"] = c / c.shift(20) - 1.0
        g["mom_60d"] = c / c.shift(60) - 1.0
        g["vol_20d"] = g["log_ret_1d"].rolling(20, min_periods=20).std(ddof=1)

        tr = pd.concat([(h - lo), (h - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
        g["atr_14"] = tr.rolling(14, min_periods=14).mean() / c.where(c > 0.0)
        # Keep INR ATR on point-in-time raw price scale so future splits never rescale past rows.
        g["atr_14_inr"] = g["atr_14"] * g["close_raw"].astype(float)

        vol_mean = v.rolling(20, min_periods=20).mean()
        vol_std = v.rolling(20, min_periods=20).std(ddof=1)
        g["vol_z_20d"] = (v - vol_mean) / vol_std.where(vol_std > 0.0)
        g["rel_strength_20d"] = g["mom_20d"] - g["bench_mom_20d"]
        frames.append(g)

    out = pd.concat(frames, ignore_index=True).sort_values(["session_date", "symbol"])
    clean_cols = [*FEATURE_COLS, "atr_14_inr"]
    out[clean_cols] = out[clean_cols].replace([np.inf, -np.inf], np.nan)
    keep = [
        "symbol",
        "masked_symbol",
        "sector",
        "session_date",
        "as_of_utc",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "atr_14_inr",
        *FEATURE_COLS,
    ]
    return out[keep].reset_index(drop=True)


def label_forward_trade(
    bars_df: pd.DataFrame,
    *,
    horizon: int = 5,
    ref_qty: int = 40,
    fee_schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
) -> pd.DataFrame:
    """Label 5-session reference net return from `t+1` open to `t+1+horizon` open on raw prices.

    Column `ref_trade_net_ret_5d` represents the unstopped reference trade for `horizon` sessions.
    Rows whose `[t+1, t+1+horizon]` window is missing or hits `is_delisted=True` remain NaN.
    """
    if horizon < 1 or ref_qty < 1:
        raise ValidationError("horizon and ref_qty must be >= 1.")

    rows: list[dict[str, object]] = []
    for sym, grp in bars_df.groupby("symbol", sort=True):
        g = grp.sort_values("session_date").reset_index(drop=True)
        n = len(g)
        dates = g["session_date"].astype(str).tolist()
        opens = g["open_raw"].astype(float).tolist()
        splits = g["split_ratio"].astype(float).tolist()
        divs = g["dividend_inr"].astype(float).tolist()
        delisted = (
            g["is_delisted"].astype(bool).tolist() if "is_delisted" in g.columns else [False] * n
        )

        for i in range(n):
            entry_idx = i + 1
            exit_idx = i + 1 + horizon
            if exit_idx >= n or any(delisted[entry_idx : exit_idx + 1]):
                rows.append(
                    {
                        "symbol": str(sym),
                        "session_date": dates[i],
                        "entry_session_date": dates[entry_idx] if entry_idx < n else None,
                        "exit_session_date": None,
                        "ref_trade_net_ret_5d": np.nan,
                        "label_pos_net": np.nan,
                    }
                )
                continue

            buy_px = apply_slippage(Side.BUY, Decimal(str(opens[entry_idx])), fee_schedule)
            sell_px = apply_slippage(Side.SELL, Decimal(str(opens[exit_idx])), fee_schedule)
            qty_held = ref_qty
            div_cash = ZERO
            for k in range(entry_idx + 1, exit_idx + 1):
                if splits[k] != 1.0 and splits[k] > 0.0:
                    qty_held = max(1, round(qty_held * splits[k]))
                if divs[k] > 0.0:
                    div_cash += Decimal(qty_held) * Decimal(str(divs[k]))

            buy_fees = estimate_order_fees(Side.BUY, ref_qty, buy_px, fee_schedule)
            sell_fees = estimate_order_fees(Side.SELL, qty_held, sell_px, fee_schedule)
            cost = Decimal(ref_qty) * buy_px + buy_fees
            proceeds = Decimal(qty_held) * sell_px - sell_fees + div_cash
            net_ret = float((proceeds - cost) / cost) if cost > 0 else np.nan
            label = (1.0 if net_ret > 0.0 else 0.0) if np.isfinite(net_ret) else np.nan
            rows.append(
                {
                    "symbol": str(sym),
                    "session_date": dates[i],
                    "entry_session_date": dates[entry_idx],
                    "exit_session_date": dates[exit_idx],
                    "ref_trade_net_ret_5d": net_ret,
                    "label_pos_net": label,
                }
            )

    return pd.DataFrame(rows).sort_values(["session_date", "symbol"]).reset_index(drop=True)
