"""Quantitative research engine: synthetic data, validation, features, models, backtest."""

from deskpilot.research.backtest import (
    BacktestResult,
    EquityPoint,
    TradeRecord,
    run_portfolio_backtest,
)
from deskpilot.research.data import (
    adjust_ohlc_point_in_time,
    query_bars_duckdb,
    save_parquet_and_manifest,
    validate_bars_df,
)
from deskpilot.research.features import FEATURE_COLS, compute_features, label_forward_trade
from deskpilot.research.models import (
    ConstantFrequencyBaseline,
    GradientBoostingBaseline,
    LogisticBaseline,
    MomentumRuleBaseline,
    evaluate_predictions,
)
from deskpilot.research.synthetic import generate_synthetic_bars
from deskpilot.research.walkforward import (
    build_purged_folds,
    check_no_lookahead_leakage,
    run_walkforward,
)

__all__ = [
    "FEATURE_COLS",
    "BacktestResult",
    "ConstantFrequencyBaseline",
    "EquityPoint",
    "GradientBoostingBaseline",
    "LogisticBaseline",
    "MomentumRuleBaseline",
    "TradeRecord",
    "adjust_ohlc_point_in_time",
    "build_purged_folds",
    "check_no_lookahead_leakage",
    "compute_features",
    "evaluate_predictions",
    "generate_synthetic_bars",
    "label_forward_trade",
    "query_bars_duckdb",
    "run_portfolio_backtest",
    "run_walkforward",
    "save_parquet_and_manifest",
    "validate_bars_df",
]
