"""Tests for DeskPilot quantitative research engine."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from deskpilot.contracts import Side, ValidationError, round_paise
from deskpilot.math.fees import (
    DEFAULT_NSE_DELIVERY_FEES,
    apply_slippage,
    doubled_friction,
    estimate_order_fees,
)
from deskpilot.math.sizing import SizingInput, compute_position_size
from deskpilot.research import (
    adjust_ohlc_point_in_time,
    build_purged_folds,
    check_no_lookahead_leakage,
    generate_synthetic_bars,
    query_bars_duckdb,
    run_portfolio_backtest,
    run_walkforward,
    save_parquet_and_manifest,
    validate_bars_df,
)


def _mini_bar(
    symbol: str,
    ds: str,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    *,
    split_ratio: float = 1.0,
    dividend_inr: float = 0.0,
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "masked_symbol": "SYN_001",
        "sector": "IT",
        "session_date": ds,
        "as_of_utc": f"{ds}T10:00:00+00:00",
        "available_at_utc": f"{ds}T10:05:00+00:00",
        "open_raw": open_p,
        "high_raw": high_p,
        "low_raw": low_p,
        "close_raw": close_p,
        "volume_raw": 100000,
        "adj_factor": 1.0,
        "split_ratio": split_ratio,
        "dividend_inr": dividend_inr,
        "is_delisted": False,
        "source": "synthetic_fixture",
    }


def test_synthetic_manifest_integrity() -> None:
    bars, bench, manifest = generate_synthetic_bars(seed=42, n_symbols=6, n_sessions=260)
    assert manifest["is_synthetic"] is True
    assert "never present synthetic returns" in str(manifest["warning"]).lower()

    digest = hashlib.sha256(
        bars.to_csv(index=False, lineterminator="\n").encode("utf-8")
    ).hexdigest()
    assert manifest["sha256"] == digest

    actions = manifest["corporate_actions"]
    assert isinstance(actions, list)
    types = {str(a["type"]) for a in actions}
    assert {"split", "dividend"}.issubset(types)

    summary = validate_bars_df(bars, bench)
    assert summary["valid"] is True
    assert summary["split_count"] == 1
    assert summary["dividend_count"] == 1
    assert summary["delisting_count"] == 1


def test_validator_rejects_corrupt_bars() -> None:
    bars, _, _ = generate_synthetic_bars(seed=7, n_symbols=2, n_sessions=20)

    dup = pd.concat([bars, bars.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValidationError, match="Duplicate"):
        validate_bars_df(dup)

    bad_ohlc = bars.copy()
    bad_ohlc.loc[0, "high_raw"] = bad_ohlc.loc[0, "low_raw"] - 1.0
    with pytest.raises(ValidationError, match="OHLC"):
        validate_bars_df(bad_ohlc)

    neg_vol = bars.copy()
    neg_vol.loc[0, "volume_raw"] = -10
    with pytest.raises(ValidationError, match="volume_raw"):
        validate_bars_df(neg_vol)


def test_point_in_time_adjustment_no_leak_or_double_adjust() -> None:
    bars, _, manifest = generate_synthetic_bars(seed=42, n_symbols=3, n_sessions=60)
    actions = manifest["corporate_actions"]
    assert isinstance(actions, list)
    split_action = next(a for a in actions if a["type"] == "split")
    split_sym = str(split_action["symbol"])
    split_date = str(split_action["session_date"])

    all_dates = sorted(bars["session_date"].astype(str).unique().tolist())
    split_idx = all_dates.index(split_date)
    pre_cutoff = all_dates[split_idx - 1]
    post_cutoff = all_dates[split_idx + 1]

    pre_adj = adjust_ohlc_point_in_time(bars, pre_cutoff)
    pre_sym = pre_adj[pre_adj["symbol"] == split_sym]
    assert (pre_sym["pit_adj_factor"] == 1.0).all()

    post_adj = adjust_ohlc_point_in_time(bars, post_cutoff)
    post_sym = post_adj[post_adj["symbol"] == split_sym].sort_values("session_date")
    pre_row = post_sym[post_sym["session_date"] == pre_cutoff].iloc[0]
    assert float(pre_row["pit_adj_factor"]) == pytest.approx(0.5)

    with pytest.raises(ValidationError, match="double adjustment"):
        adjust_ohlc_point_in_time(post_adj, post_cutoff)


def test_lookahead_leakage_detector() -> None:
    bars, bench, _ = generate_synthetic_bars(seed=42, n_symbols=3, n_sessions=120)
    dates = sorted(bars["session_date"].astype(str).unique().tolist())
    cutoff = dates[80]

    assert check_no_lookahead_leakage(bars, bench, cutoff, inject_bug=False) is True
    assert check_no_lookahead_leakage(bars, bench, cutoff, inject_bug=True) is False


def test_purged_walkforward_no_window_overlap() -> None:
    bars, bench, _ = generate_synthetic_bars(seed=42, n_symbols=4, n_sessions=210)
    dates = sorted(bars["session_date"].astype(str).unique().tolist())
    folds, holdout = build_purged_folds(
        dates, train_min_days=100, val_days=25, holdout_days=40, purge_sessions=6
    )
    assert len(holdout) == 40
    holdout_set = set(holdout)
    for fold in folds:
        train_dates = fold["train_dates"]
        val_dates = fold["val_dates"]
        assert isinstance(train_dates, list) and isinstance(val_dates, list)
        assert not (set(train_dates) & holdout_set)
        assert not (set(val_dates) & holdout_set)
        train_end_idx = dates.index(str(train_dates[-1]))
        val_start_idx = dates.index(str(val_dates[0]))
        assert train_end_idx + 6 < val_start_idx

    wf = run_walkforward(bars, bench, horizon=5, holdout_days=40, train_min_days=100, val_days=25)
    oos_df = wf["oos_predictions"]
    assert isinstance(oos_df, pd.DataFrame)
    assert (oos_df["exit_session_date"].astype(str) < holdout[0]).all()

    metrics = wf["model_metrics"]
    assert isinstance(metrics, dict)
    assert set(metrics.keys()) == {"constant", "momentum_rule", "logistic", "hist_gb"}
    for m in metrics.values():
        assert isinstance(m, dict)
        assert 0.0 <= float(str(m["brier_score"])) <= 1.0

    # Mutating holdout prices must not affect dev OOS predictions or metrics.
    bars_holdout_mut = bars.copy()
    mask_ho = bars_holdout_mut["session_date"].astype(str) >= holdout[0]
    for col in ("open_raw", "high_raw", "low_raw", "close_raw"):
        bars_holdout_mut[col] = bars_holdout_mut[col].astype(float)
        bars_holdout_mut.loc[mask_ho, col] = bars_holdout_mut.loc[mask_ho, col] * 10.0
    wf_mut = run_walkforward(
        bars_holdout_mut, bench, horizon=5, holdout_days=40, train_min_days=100, val_days=25
    )
    oos_mut = wf_mut["oos_predictions"]
    assert isinstance(oos_mut, pd.DataFrame)
    pd.testing.assert_frame_equal(oos_df, oos_mut, check_exact=True)


def test_hand_calculated_backtest_ledger_and_friction_sensitivity() -> None:
    bars = pd.DataFrame(
        [
            _mini_bar("AAA", "2025-01-02", 249.0, 251.0, 248.0, 250.0),
            _mini_bar("AAA", "2025-01-03", 250.0, 252.0, 245.0, 248.0),
            _mini_bar("AAA", "2025-01-06", 230.0, 232.0, 228.0, 231.0),
        ]
    )
    candidates = pd.DataFrame(
        [
            {
                "symbol": "AAA",
                "session_date": "2025-01-02",
                "model_prob": 0.75,
                "price_cap": 255.0,
                "stop_price": 240.0,
                "round_trip_friction_per_share": 1.0,
            }
        ]
    )
    starting_cash = Decimal("100000.00")
    res = run_portfolio_backtest(bars, candidates, starting_cash=starting_cash)

    assert len(res.trades) == 1
    trade = res.trades[0]
    assert trade.exit_reason == "stop_gap"
    expected_sizing = compute_position_size(
        SizingInput(
            equity=starting_cash,
            cash_available=starting_cash,
            risk_fraction=Decimal("0.005"),
            price_cap=Decimal("255.00"),
            stop_price=Decimal("240.00"),
            round_trip_friction_per_share=Decimal("1.00"),
            exposure_cap_fraction=Decimal("0.10"),
            fee_schedule=DEFAULT_NSE_DELIVERY_FEES,
        )
    )
    assert trade.quantity == expected_sizing.q_final
    entry_px = apply_slippage(Side.BUY, Decimal("250.0"), DEFAULT_NSE_DELIVERY_FEES)
    exit_px = apply_slippage(Side.SELL, Decimal("230.0"), DEFAULT_NSE_DELIVERY_FEES)
    entry_fees = estimate_order_fees(Side.BUY, trade.quantity, entry_px, DEFAULT_NSE_DELIVERY_FEES)
    exit_fees = estimate_order_fees(Side.SELL, trade.quantity, exit_px, DEFAULT_NSE_DELIVERY_FEES)
    expected_net = round_paise(
        Decimal(trade.quantity) * (exit_px - entry_px) - entry_fees - exit_fees
    )
    assert trade.entry_price == entry_px
    assert trade.exit_price == exit_px
    assert trade.entry_fees == entry_fees
    assert trade.exit_fees == exit_fees
    assert trade.net_pnl == expected_net
    assert res.equity_curve[-1].cash == round_paise(starting_cash + expected_net)
    assert res.reconciliation_error <= Decimal("0.02")

    dbl_res = run_portfolio_backtest(
        bars,
        candidates,
        starting_cash=starting_cash,
        fee_schedule=doubled_friction(DEFAULT_NSE_DELIVERY_FEES),
    )
    assert dbl_res.equity_curve[-1].equity <= res.equity_curve[-1].equity


def test_duckdb_parquet_cutoff_query(tmp_path: Path) -> None:
    bars, _, manifest = generate_synthetic_bars(seed=11, n_symbols=2, n_sessions=20)
    pq_path, mf_path = save_parquet_and_manifest(bars, tmp_path / "store", manifest)
    assert pq_path.exists()
    loaded_manifest = json.loads(mf_path.read_text(encoding="utf-8"))
    assert loaded_manifest["parquet_file"] == "bars.parquet"
    assert len(loaded_manifest["parquet_sha256"]) == 64

    dates = sorted(bars["session_date"].astype(str).unique().tolist())
    cutoff = dates[9]
    queried = query_bars_duckdb(pq_path, cutoff)
    assert not queried.empty
    assert str(queried["session_date"].max()) <= cutoff
    assert len(queried) == 20


def test_same_day_split_and_dividend_pit_adjustment() -> None:
    df = pd.DataFrame(
        [
            _mini_bar("AAA", "2025-01-02", 200.0, 202.0, 198.0, 200.0),
            _mini_bar(
                "AAA",
                "2025-01-03",
                95.0,
                96.0,
                94.0,
                95.0,
                split_ratio=2.0,
                dividend_inr=5.0,
            ),
        ]
    )
    adj = adjust_ohlc_point_in_time(df, "2025-01-03").sort_values("session_date")
    # Post-split prior close = 200 / 2 = 100; ex-div factor = (100 - 5) / 100 = 0.95 -> 0.475.
    assert float(adj.iloc[0]["pit_adj_factor"]) == pytest.approx(0.475)
    assert float(adj.iloc[0]["adj_close"]) == pytest.approx(95.0)
    assert float(adj.iloc[1]["pit_adj_factor"]) == pytest.approx(1.0)


def test_backtest_split_entry_price_and_drawdown_veto() -> None:
    split_bars = pd.DataFrame(
        [
            _mini_bar("AAA", "2025-01-02", 200.0, 202.0, 198.0, 200.0),
            _mini_bar("AAA", "2025-01-03", 200.0, 202.0, 198.0, 200.0),
            _mini_bar("AAA", "2025-01-06", 100.0, 102.0, 99.0, 101.0, split_ratio=2.0),
            _mini_bar("AAA", "2025-01-07", 101.0, 103.0, 100.0, 102.0),
        ]
    )
    split_cands = pd.DataFrame(
        [
            {
                "symbol": "AAA",
                "session_date": "2025-01-02",
                "model_prob": 0.7,
                "price_cap": 205.0,
                "stop_price": 190.0,
                "round_trip_friction_per_share": 1.0,
            }
        ]
    )
    split_res = run_portfolio_backtest(
        split_bars, split_cands, starting_cash=Decimal("100000.00"), holding_sessions=2
    )
    assert len(split_res.trades) == 1
    st_trade = split_res.trades[0]
    raw_entry = apply_slippage(Side.BUY, Decimal("200.0"), DEFAULT_NSE_DELIVERY_FEES)
    assert st_trade.entry_price == round_paise(raw_entry / Decimal("2"))
    assert split_res.reconciliation_error <= Decimal("0.02")

    dd_bars = pd.DataFrame(
        [
            _mini_bar("AAA", "2025-01-02", 100.0, 101.0, 99.0, 100.0),
            _mini_bar("AAA", "2025-01-03", 100.0, 101.0, 99.0, 100.0),
            _mini_bar("AAA", "2025-01-06", 40.0, 41.0, 39.0, 40.0),
            _mini_bar("AAA", "2025-01-07", 40.0, 41.0, 39.0, 40.0),
        ]
    )
    dd_cands = pd.DataFrame(
        [
            {
                "symbol": "AAA",
                "session_date": "2025-01-02",
                "model_prob": 0.8,
                "price_cap": 105.0,
                "stop_price": 90.0,
                "round_trip_friction_per_share": 1.0,
            },
            {
                "symbol": "AAA",
                "session_date": "2025-01-06",
                "model_prob": 0.8,
                "price_cap": 45.0,
                "stop_price": 35.0,
                "round_trip_friction_per_share": 1.0,
            },
        ]
    )
    dd_res = run_portfolio_backtest(
        dd_bars,
        dd_cands,
        starting_cash=Decimal("10000.00"),
        risk_fraction=Decimal("0.05"),
        exposure_cap_fraction=Decimal("0.50"),
    )
    assert len(dd_res.trades) == 1
    assert dd_res.skipped_entries == 1
