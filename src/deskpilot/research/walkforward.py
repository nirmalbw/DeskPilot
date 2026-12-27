"""Purged expanding-window walk-forward evaluation and look-ahead leakage checks."""

from __future__ import annotations

import pandas as pd

from deskpilot.contracts import ValidationError
from deskpilot.math.fees import DEFAULT_NSE_DELIVERY_FEES, FeeSchedule
from deskpilot.research.features import FEATURE_COLS, compute_features, label_forward_trade
from deskpilot.research.models import (
    ConstantFrequencyBaseline,
    GradientBoostingBaseline,
    LogisticBaseline,
    MomentumRuleBaseline,
    evaluate_predictions,
)


def build_purged_folds(
    dates: list[str],
    *,
    train_min_days: int = 100,
    val_days: int = 25,
    holdout_days: int = 40,
    purge_sessions: int = 6,
) -> tuple[list[dict[str, object]], list[str]]:
    """Split trading dates chronologically into purged walk-forward folds and locked holdout."""
    if train_min_days < 1 or val_days < 1 or holdout_days < 0 or purge_sessions < 0:
        raise ValidationError("Fold sizes must be positive and holdout/purge non-negative.")

    sorted_dates = sorted({str(d) for d in dates})
    if len(sorted_dates) <= holdout_days:
        raise ValidationError("Not enough unique dates for requested holdout_days.")

    holdout_dates = sorted_dates[-holdout_days:] if holdout_days > 0 else []
    dev_dates = sorted_dates[:-holdout_days] if holdout_days > 0 else sorted_dates

    folds: list[dict[str, object]] = []
    val_start_idx = train_min_days
    while val_start_idx < len(dev_dates):
        val_end_idx = min(len(dev_dates), val_start_idx + val_days)
        train_cutoff_idx = val_start_idx - purge_sessions
        if train_cutoff_idx <= 0:
            break
        train_dates = dev_dates[:train_cutoff_idx]
        purged_dates = dev_dates[train_cutoff_idx:val_start_idx]
        val_dates = dev_dates[val_start_idx:val_end_idx]
        folds.append(
            {
                "fold_id": len(folds),
                "train_dates": train_dates,
                "purged_dates": purged_dates,
                "val_dates": val_dates,
                "train_end": train_dates[-1],
                "val_start": val_dates[0],
                "val_end": val_dates[-1],
            }
        )
        val_start_idx = val_end_idx

    return folds, holdout_dates


def run_walkforward(
    bars_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    *,
    horizon: int = 5,
    holdout_days: int = 40,
    train_min_days: int = 100,
    val_days: int = 25,
    fee_schedule: FeeSchedule = DEFAULT_NSE_DELIVERY_FEES,
) -> dict[str, object]:
    """Run purged walk-forward training and out-of-sample evaluation across all four baselines."""
    purge_sessions = horizon + 1
    dates = sorted(bars_df["session_date"].astype(str).unique().tolist())
    folds, holdout_dates = build_purged_folds(
        dates,
        train_min_days=train_min_days,
        val_days=val_days,
        holdout_days=holdout_days,
        purge_sessions=purge_sessions,
    )
    if not folds:
        raise ValidationError("No walk-forward folds generated; supply more sessions.")

    # Cap label computation to dev dates so holdout prices are never read during dev evaluation.
    dev_bars = (
        bars_df[bars_df["session_date"].astype(str) < holdout_dates[0]].copy()
        if holdout_dates
        else bars_df
    )
    labels_df = label_forward_trade(dev_bars, horizon=horizon, fee_schedule=fee_schedule)
    oos_frames: list[pd.DataFrame] = []
    fold_diagnostics: list[dict[str, object]] = []

    for fold in folds:
        raw_train = fold["train_dates"]
        raw_val = fold["val_dates"]
        raw_purged = fold["purged_dates"]
        assert isinstance(raw_train, list)
        assert isinstance(raw_val, list)
        assert isinstance(raw_purged, list)
        train_dates = {str(d) for d in raw_train}
        val_dates = {str(d) for d in raw_val}
        val_start = str(fold["val_start"])
        val_end = str(fold["val_end"])

        feat_df = compute_features(bars_df, benchmark_df, cutoff_date=val_end)
        merged = feat_df.merge(labels_df, on=["symbol", "session_date"], how="left")

        train_df = merged[
            merged["session_date"].astype(str).isin(train_dates)
            & merged["label_pos_net"].notna()
            & (merged["exit_session_date"].astype(str) < val_start)
        ].reset_index(drop=True)
        val_mask = (
            merged["session_date"].astype(str).isin(val_dates) & merged["label_pos_net"].notna()
        )
        if holdout_dates:
            val_mask = val_mask & (merged["exit_session_date"].astype(str) < holdout_dates[0])
        val_df = merged[val_mask].reset_index(drop=True)
        if train_df.empty or val_df.empty:
            continue

        X_train = train_df[FEATURE_COLS]
        y_train = train_df["label_pos_net"].astype(int)
        X_val = val_df[FEATURE_COLS]

        const_m = ConstantFrequencyBaseline().fit(X_train, y_train)
        mom_m = MomentumRuleBaseline().fit(X_train, y_train)
        log_m = LogisticBaseline(calibrate=False).fit(X_train, y_train)
        gb_m = GradientBoostingBaseline().fit(X_train, y_train)

        out = val_df[
            [
                "symbol",
                "masked_symbol",
                "sector",
                "session_date",
                "open_raw",
                "close_raw",
                "atr_14_inr",
                "exit_session_date",
                "ref_trade_net_ret_5d",
                "label_pos_net",
            ]
        ].copy()
        out["fold_id"] = int(str(fold["fold_id"]))
        out["prob_constant"] = const_m.predict_proba(X_val)
        out["prob_momentum_rule"] = mom_m.predict_proba(X_val)
        out["prob_logistic"] = log_m.predict_proba(X_val)
        out["prob_hist_gb"] = gb_m.predict_proba(X_val)
        out["model_prob"] = out["prob_logistic"]
        oos_frames.append(out)

        fold_diagnostics.append(
            {
                "fold_id": int(str(fold["fold_id"])),
                "train_end": str(fold["train_end"]),
                "val_start": val_start,
                "val_end": val_end,
                "n_train": int(len(train_df)),
                "n_val": int(len(val_df)),
                "n_purged_dates": len(raw_purged),
            }
        )

    if not oos_frames:
        raise ValidationError("Walk-forward produced zero valid out-of-sample rows.")

    oos_df = (
        pd.concat(oos_frames, ignore_index=True)
        .sort_values(["session_date", "symbol"])
        .reset_index(drop=True)
    )
    y_true = oos_df["label_pos_net"].astype(int).tolist()
    model_metrics = {
        "constant": evaluate_predictions(y_true, oos_df["prob_constant"].astype(float).tolist()),
        "momentum_rule": evaluate_predictions(
            y_true, oos_df["prob_momentum_rule"].astype(float).tolist()
        ),
        "logistic": evaluate_predictions(y_true, oos_df["prob_logistic"].astype(float).tolist()),
        "hist_gb": evaluate_predictions(y_true, oos_df["prob_hist_gb"].astype(float).tolist()),
    }
    return {
        "oos_predictions": oos_df,
        "folds": fold_diagnostics,
        "holdout_dates": holdout_dates,
        "purge_sessions": purge_sessions,
        "model_metrics": model_metrics,
    }


def check_no_lookahead_leakage(
    bars_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    cutoff_date: str,
    *,
    inject_bug: bool = False,
) -> bool:
    """Mutate all bars after `cutoff_date` and confirm features `<= cutoff_date` stay identical."""
    mask_bars = bars_df["session_date"].astype(str) > cutoff_date
    mask_bench = benchmark_df["session_date"].astype(str) > cutoff_date
    if not bool(mask_bars.any()):
        raise ValidationError("cutoff_date must precede the final session for leakage testing.")

    bars_mut = bars_df.copy()
    bench_mut = benchmark_df.copy()
    for col in ("open_raw", "high_raw", "low_raw", "close_raw"):
        bars_mut[col] = bars_mut[col].astype(float)
        bench_mut[col] = bench_mut[col].astype(float)
        bars_mut.loc[mask_bars, col] = bars_mut.loc[mask_bars, col] * 5.0
        bench_mut.loc[mask_bench, col] = bench_mut.loc[mask_bench, col] * 5.0
    bars_mut["volume_raw"] = bars_mut["volume_raw"].astype(float)
    bench_mut["volume_raw"] = bench_mut["volume_raw"].astype(float)
    bars_mut.loc[mask_bars, "volume_raw"] = bars_mut.loc[mask_bars, "volume_raw"] * 10.0
    bench_mut.loc[mask_bench, "volume_raw"] = bench_mut.loc[mask_bench, "volume_raw"] * 10.0
    if "split_ratio" in bars_mut.columns:
        bars_mut["split_ratio"] = bars_mut["split_ratio"].astype(float)
        bars_mut.loc[mask_bars, "split_ratio"] = 2.0
    if "dividend_inr" in bars_mut.columns:
        bars_mut["dividend_inr"] = bars_mut["dividend_inr"].astype(float)
        bars_mut.loc[mask_bars, "dividend_inr"] = 10.0
    if "available_at_utc" in bars_mut.columns:
        bars_mut.loc[mask_bars, "available_at_utc"] = "2099-01-01T00:00:00+00:00"
    if "available_at_utc" in bench_mut.columns:
        bench_mut.loc[mask_bench, "available_at_utc"] = "2099-01-01T00:00:00+00:00"

    # Omit cutoff_date when testing the injected bug so shift(-1) sees mutated future bars.
    eval_cutoff = None if inject_bug else cutoff_date
    f_orig = compute_features(
        bars_df, benchmark_df, cutoff_date=eval_cutoff, inject_lookahead_bug=inject_bug
    )
    f_mut = compute_features(
        bars_mut, bench_mut, cutoff_date=eval_cutoff, inject_lookahead_bug=inject_bug
    )
    cols = ["symbol", "session_date", *FEATURE_COLS, "atr_14_inr"]
    f_orig = f_orig[f_orig["session_date"].astype(str) <= cutoff_date][cols].reset_index(drop=True)
    f_mut = f_mut[f_mut["session_date"].astype(str) <= cutoff_date][cols].reset_index(drop=True)
    try:
        pd.testing.assert_frame_equal(f_orig, f_mut, check_exact=True)
    except AssertionError:
        return False
    return True
