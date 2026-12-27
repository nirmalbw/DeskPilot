"""Pure NSE fee, position sizing, stress, and evaluation math."""

from deskpilot.math.fees import (
    DEFAULT_NSE_DELIVERY_FEES,
    FeeSchedule,
    apply_slippage,
    doubled_friction,
    estimate_order_fees,
    estimate_round_trip_cost,
)
from deskpilot.math.metrics import (
    brier_score,
    equity_curve_metrics,
    paired_moving_block_bootstrap,
    reliability_bins,
)
from deskpilot.math.sizing import SizingInput, compute_position_size
from deskpilot.math.stress import (
    GapStressResult,
    HistoricalStressResult,
    gap_shock_impact,
    historical_vector_stress,
)

__all__ = [
    "DEFAULT_NSE_DELIVERY_FEES",
    "FeeSchedule",
    "GapStressResult",
    "HistoricalStressResult",
    "SizingInput",
    "apply_slippage",
    "brier_score",
    "compute_position_size",
    "doubled_friction",
    "equity_curve_metrics",
    "estimate_order_fees",
    "estimate_round_trip_cost",
    "gap_shock_impact",
    "historical_vector_stress",
    "paired_moving_block_bootstrap",
    "reliability_bins",
]
