"""Pure-stdlib equity-curve, calibration, and paired moving-block bootstrap metrics."""

from __future__ import annotations

import math
import random
import statistics

from deskpilot.contracts import ValidationError


def _percentile(sorted_vals: list[float], q: float) -> float:
    idx = q * (len(sorted_vals) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _validate_binary_probs(y_true: list[int], y_prob: list[float]) -> None:
    if len(y_true) != len(y_prob):
        raise ValidationError("y_true and y_prob must have identical length.")
    for y in y_true:
        if y not in (0, 1):
            raise ValidationError("y_true entries must be 0 or 1.")
    for p in y_prob:
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            raise ValidationError("y_prob entries must be finite and in [0, 1].")


def equity_curve_metrics(
    daily_returns: list[float],
    risk_free_annual: float = 0.06,
    sessions_per_year: int = 252,
) -> dict[str, float]:
    """Compute summary return, volatility, Sharpe, and max drawdown from daily returns."""
    if sessions_per_year <= 0:
        raise ValidationError("sessions_per_year must be positive.")
    if not math.isfinite(risk_free_annual):
        raise ValidationError("risk_free_annual must be finite.")
    if not all(math.isfinite(r) for r in daily_returns):
        raise ValidationError("daily_returns must contain only finite values.")
    if not daily_returns:
        return {
            "total_return": 0.0,
            "mean_daily_return": 0.0,
            "annualized_return": 0.0,
            "annualized_vol": 0.0,
            "sharpe": 0.0,
            "max_drawdown": 0.0,
            "n_sessions": 0.0,
        }

    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    for r in daily_returns:
        equity *= 1.0 + r
        if equity > peak:
            peak = equity
        if peak > 0.0:
            dd = (peak - equity) / peak
            if dd > max_drawdown:
                max_drawdown = dd

    n = len(daily_returns)
    total_return = equity - 1.0
    mean_daily = statistics.fmean(daily_returns)
    annualized_return = equity ** (sessions_per_year / n) - 1.0 if equity > 0.0 else -1.0
    std_daily = statistics.stdev(daily_returns) if n >= 2 else 0.0
    annualized_vol = std_daily * math.sqrt(sessions_per_year)
    rf_daily = risk_free_annual / sessions_per_year
    sharpe = (
        ((mean_daily - rf_daily) / std_daily) * math.sqrt(sessions_per_year)
        if std_daily > 0.0
        else 0.0
    )

    return {
        "total_return": total_return,
        "mean_daily_return": mean_daily,
        "annualized_return": annualized_return,
        "annualized_vol": annualized_vol,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown,
        "n_sessions": float(n),
    }


def brier_score(y_true: list[int], y_prob: list[float]) -> float:
    """Compute mean squared probability error (lower is better)."""
    _validate_binary_probs(y_true, y_prob)
    if not y_true:
        raise ValidationError("y_true and y_prob must not be empty.")
    return statistics.fmean((p - y) ** 2 for y, p in zip(y_true, y_prob, strict=True))


def reliability_bins(
    y_true: list[int],
    y_prob: list[float],
    n_bins: int = 5,
) -> list[dict[str, float | int]]:
    """Group probabilities into equal-width bins and return summary stats for populated bins."""
    if n_bins < 1:
        raise ValidationError("n_bins must be >= 1.")
    _validate_binary_probs(y_true, y_prob)
    if not y_true:
        return []

    buckets: list[list[tuple[float, int]]] = [[] for _ in range(n_bins)]
    for y, p in zip(y_true, y_prob, strict=True):
        idx = min(n_bins - 1, int(p * n_bins))
        buckets[idx].append((p, y))

    result: list[dict[str, float | int]] = []
    for idx, pairs in enumerate(buckets):
        if not pairs:
            continue
        result.append(
            {
                "bin_index": idx,
                "bin_low": idx / n_bins,
                "bin_high": (idx + 1) / n_bins,
                "count": len(pairs),
                "mean_prob": statistics.fmean(p for p, _ in pairs),
                "empirical_rate": statistics.fmean(y for _, y in pairs),
            }
        )
    return result


def paired_moving_block_bootstrap(
    diff: list[float],
    block_length: int = 5,
    n_boot: int = 2000,
    seed: int = 42,
    ci: float = 0.95,
) -> dict[str, float | int]:
    """Estimate percentile confidence interval for the mean paired difference."""
    if not diff:
        raise ValidationError("diff must not be empty.")
    if block_length < 1:
        raise ValidationError("block_length must be >= 1.")
    if n_boot < 1:
        raise ValidationError("n_boot must be >= 1.")
    if not (0.0 < ci < 1.0):
        raise ValidationError("ci must be strictly between 0 and 1.")
    if not all(math.isfinite(d) for d in diff):
        raise ValidationError("diff must contain only finite values.")

    n = len(diff)
    b = min(block_length, n)
    n_blocks = math.ceil(n / b)
    max_start = n - b
    rng = random.Random(seed)

    boot_means: list[float] = []
    for _ in range(n_boot):
        sample: list[float] = []
        for _ in range(n_blocks):
            start = rng.randint(0, max_start)
            sample.extend(diff[start : start + b])
        boot_means.append(statistics.fmean(sample[:n]))
    boot_means.sort()

    alpha = 1.0 - ci
    return {
        "mean_diff": statistics.fmean(diff),
        "ci_low": _percentile(boot_means, alpha / 2.0),
        "ci_high": _percentile(boot_means, 1.0 - alpha / 2.0),
        "n_obs": n,
        "block_length": b,
        "n_boot": n_boot,
        "seed": seed,
        "ci_level": ci,
    }
