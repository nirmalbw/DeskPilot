"""Bar validation, point-in-time adjustment, Parquet manifest, and DuckDB cutoff queries."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from deskpilot.contracts import ValidationError

REQUIRED_BAR_COLS = (
    "symbol",
    "masked_symbol",
    "sector",
    "session_date",
    "as_of_utc",
    "available_at_utc",
    "open_raw",
    "high_raw",
    "low_raw",
    "close_raw",
    "volume_raw",
    "adj_factor",
    "split_ratio",
    "dividend_inr",
    "is_delisted",
    "source",
)


def _check_not_adjusted(df: pd.DataFrame) -> None:
    if "is_adjusted" in df.columns and bool(df["is_adjusted"].fillna(False).any()):
        raise ValidationError("Bars are already adjusted; refusing double adjustment.")


def validate_bars_df(
    df: pd.DataFrame,
    benchmark_df: pd.DataFrame | None = None,
) -> dict[str, object]:
    """Validate daily bar schema, OHLC integrity, causality timestamps, and calendar gaps."""
    if df.empty:
        raise ValidationError("Bars DataFrame must not be empty.")
    missing = [col for col in REQUIRED_BAR_COLS if col not in df.columns]
    if missing:
        raise ValidationError(f"Missing required bar columns: {missing}")
    _check_not_adjusted(df)

    if df.duplicated(subset=["symbol", "session_date"]).any():
        raise ValidationError("Duplicate (symbol, session_date) rows detected.")

    for col in ("open_raw", "high_raw", "low_raw", "close_raw", "adj_factor", "split_ratio"):
        vals = pd.to_numeric(df[col], errors="coerce")
        if vals.isna().any() or not bool(np.isfinite(vals.to_numpy(dtype=float)).all()):
            raise ValidationError(f"Column {col} contains null or non-finite values.")
        if bool((vals <= 0).any()):
            raise ValidationError(f"Column {col} must be strictly positive.")

    low = df["low_raw"].astype(float)
    open_ = df["open_raw"].astype(float)
    high = df["high_raw"].astype(float)
    close = df["close_raw"].astype(float)
    if bool(((low > open_) | (open_ > high) | (low > close) | (close > high)).any()):
        raise ValidationError("OHLC bounds violated: require low <= open, close <= high.")

    vol = pd.to_numeric(df["volume_raw"], errors="coerce")
    div = pd.to_numeric(df["dividend_inr"], errors="coerce")
    if (
        vol.isna().any()
        or not bool(np.isfinite(vol.to_numpy(dtype=float)).all())
        or bool((vol < 0).any())
    ):
        raise ValidationError("volume_raw must be finite and non-negative.")
    if (
        div.isna().any()
        or not bool(np.isfinite(div.to_numpy(dtype=float)).all())
        or bool((div < 0).any())
    ):
        raise ValidationError("dividend_inr must be finite and non-negative.")

    as_of = pd.to_datetime(df["as_of_utc"], utc=True, errors="coerce")
    avail = pd.to_datetime(df["available_at_utc"], utc=True, errors="coerce")
    if as_of.isna().any() or avail.isna().any():
        raise ValidationError("Invalid UTC timestamp in as_of_utc or available_at_utc.")
    if bool((avail < as_of).any()):
        raise ValidationError("available_at_utc precedes as_of_utc on one or more rows.")

    missing_sessions: dict[str, int] = {}
    if benchmark_df is not None and not benchmark_df.empty:
        cal = set(benchmark_df["session_date"].astype(str))
        for sym, grp in df.groupby("symbol", sort=True):
            gap = len(cal - set(grp["session_date"].astype(str)))
            if gap > 0:
                missing_sessions[str(sym)] = gap

    return {
        "valid": True,
        "row_count": int(len(df)),
        "symbol_count": int(df["symbol"].nunique()),
        "date_start": str(df["session_date"].min()),
        "date_end": str(df["session_date"].max()),
        "delayed_availability_count": int((avail > as_of).sum()),
        "split_count": int((df["split_ratio"].astype(float) != 1.0).sum()),
        "dividend_count": int((df["dividend_inr"].astype(float) > 0.0).sum()),
        "delisting_count": int(df["is_delisted"].astype(bool).sum()),
        "missing_sessions": missing_sessions,
    }


def adjust_ohlc_point_in_time(
    df: pd.DataFrame,
    cutoff_date: str,
    *,
    cutoff_utc: str | None = None,
) -> pd.DataFrame:
    """Compute adjusted OHLC/volume using only corporate actions on or before `cutoff_date`.

    Also enforces `available_at_utc <= cutoff_utc` (defaulting to end-of-day UTC for
    `cutoff_date`) when `available_at_utc` is present. Raw columns (`*_raw`) stay untouched.
    """
    _check_not_adjusted(df)
    date.fromisoformat(cutoff_date)
    work = df[df["session_date"].astype(str) <= cutoff_date].copy()
    if "available_at_utc" in work.columns:
        avail = pd.to_datetime(work["available_at_utc"], utc=True, errors="coerce")
        eff_utc = (
            pd.to_datetime(cutoff_utc, utc=True)
            if cutoff_utc is not None
            else pd.Timestamp(f"{cutoff_date}T23:59:59.999999+00:00")
        )
        work = work[avail <= eff_utc].copy()
    if work.empty:
        raise ValidationError(f"No bars available on or before cutoff_date={cutoff_date}.")
    work = work.sort_values(["symbol", "session_date"]).reset_index(drop=True)

    pit_factors = np.ones(len(work), dtype=float)
    pit_splits = np.ones(len(work), dtype=float)
    for _, idx in work.groupby("symbol", sort=False).groups.items():
        pos = np.asarray(idx, dtype=int)
        closes = work["close_raw"].to_numpy(dtype=float)[pos]
        splits = work["split_ratio"].to_numpy(dtype=float)[pos]
        divs = work["dividend_inr"].to_numpy(dtype=float)[pos]
        cum_price = 1.0
        cum_split = 1.0
        for j in range(len(pos) - 1, -1, -1):
            pit_factors[pos[j]] = cum_price
            pit_splits[pos[j]] = cum_split
            if j > 0:
                sr = splits[j]
                dv = divs[j]
                prev_base = closes[j - 1]
                if sr != 1.0 and sr > 0.0:
                    cum_price /= sr
                    cum_split *= sr
                    prev_base /= sr
                if dv > 0.0 and prev_base > 0.0:
                    cum_price *= max(0.01, (prev_base - dv) / prev_base)

    work["pit_adj_factor"] = pit_factors
    work["adj_open"] = work["open_raw"].astype(float) * pit_factors
    work["adj_high"] = work["high_raw"].astype(float) * pit_factors
    work["adj_low"] = work["low_raw"].astype(float) * pit_factors
    work["adj_close"] = work["close_raw"].astype(float) * pit_factors
    work["adj_volume"] = work["volume_raw"].astype(float) * pit_splits
    work["is_adjusted"] = True
    return work


def save_parquet_and_manifest(
    bars_df: pd.DataFrame,
    out_dir: str | Path,
    manifest: dict[str, object] | None = None,
) -> tuple[Path, Path]:
    """Write bars to Parquet and emit a JSON manifest with SHA-256 integrity digests."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = target_dir / "bars.parquet"
    manifest_path = target_dir / "manifest.json"
    bars_df.to_parquet(parquet_path, index=False)

    parquet_sha = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    df_sha = hashlib.sha256(
        bars_df.to_csv(index=False, lineterminator="\n").encode("utf-8")
    ).hexdigest()
    payload: dict[str, object] = dict(manifest) if manifest is not None else {}
    payload.setdefault("row_count", int(len(bars_df)))
    payload.setdefault("sha256", df_sha)
    payload["parquet_file"] = parquet_path.name
    payload["parquet_sha256"] = parquet_sha
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return parquet_path, manifest_path


def query_bars_duckdb(
    parquet_path: str | Path,
    cutoff_date: str,
    *,
    cutoff_utc: str | None = None,
) -> pd.DataFrame:
    """Query a Parquet bar store via DuckDB with strict date and UTC availability cutoffs."""
    date.fromisoformat(cutoff_date)
    eff_utc = (
        pd.to_datetime(cutoff_utc, utc=True).isoformat()
        if cutoff_utc is not None
        else f"{cutoff_date}T23:59:59.999999+00:00"
    )
    sql = (
        "SELECT * FROM read_parquet(?) "
        "WHERE session_date <= ? "
        "AND CAST(available_at_utc AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ) "
        "ORDER BY symbol, session_date"
    )
    with duckdb.connect(":memory:") as con:
        return con.execute(sql, [str(Path(parquet_path)), cutoff_date, eff_utc]).fetchdf()
