"""Train the stock ranker on 2010-2019 only, choosing it by purged walk-forward validation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from deskpilot.contracts import ValidationError
from deskpilot.study.data import Panel
from deskpilot.study.factors import (
    MONTH,
    SIGNALS,
    WEEK,
    forward_returns,
    rank_across,
    signal_cube,
    universe_mask,
)

TRAIN_START = "2010-01-01"
TRAIN_END = "2019-12-31"
VALIDATION_YEARS = (2014, 2015, 2016, 2017, 2018, 2019)
RULE = "momentum_rule"


class Ranker(Protocol):
    def fit(self, x: np.ndarray, y: np.ndarray) -> Any: ...
    def predict(self, x: np.ndarray) -> np.ndarray: ...


class MomentumRule:
    """Baseline with nothing to learn: rank by 12-1 momentum."""

    def __repr__(self) -> str:
        return "rank by momentum_12_1"

    def fit(self, x: np.ndarray, y: np.ndarray) -> MomentumRule:
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.asarray(x[:, list(SIGNALS).index("momentum_12_1")], dtype=float)


class Blend:
    """Average of a linear and a boosted model, each scaled to the same spread."""

    def __init__(self, *models: Ranker) -> None:
        self.models = models
        self.scales = [1.0] * len(models)

    def __repr__(self) -> str:
        return f"average of {', '.join(map(repr, self.models))}"

    def fit(self, x: np.ndarray, y: np.ndarray) -> Blend:
        self.scales = [float(np.std(m.fit(x, y).predict(x))) or 1.0 for m in self.models]
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        parts = [m.predict(x) / s for m, s in zip(self.models, self.scales, strict=True)]
        return np.asarray(np.mean(parts, axis=0), dtype=float)


def _boosted(leaves: int, rounds: int, rate: float) -> HistGradientBoostingRegressor:
    # Large leaves and few splits: monthly returns are mostly noise, so the model must stay simple.
    return HistGradientBoostingRegressor(
        max_leaf_nodes=leaves,
        max_iter=rounds,
        learning_rate=rate,
        min_samples_leaf=1000,
        l2_regularization=10.0,
        max_features=0.5,
        early_stopping=False,
        random_state=42,
    )


# Every candidate tried is listed here. Only the chosen one is ever judged on the test period.
CANDIDATES: dict[str, Callable[[], Ranker]] = {
    RULE: MomentumRule,
    "ridge": lambda: Ridge(alpha=1000.0),
    "boosted_small": lambda: _boosted(leaves=6, rounds=150, rate=0.03),
    "boosted_large": lambda: _boosted(leaves=16, rounds=300, rate=0.03),
    "blend": lambda: Blend(Ridge(alpha=1000.0), _boosted(leaves=6, rounds=150, rate=0.03)),
}


@dataclass(frozen=True)
class Features:
    """Everything later stages need, computed once for the companies that ever qualify."""

    panel: Panel
    mask: np.ndarray
    cube: np.ndarray
    forward: np.ndarray

    @classmethod
    def of(cls, panel: Panel) -> Features:
        mask = universe_mask(panel)
        ever = np.flatnonzero(mask.any(axis=0))
        panel, mask = panel.only(ever), mask[:, ever]
        return cls(panel, mask, signal_cube(panel, mask), forward_returns(panel))


@dataclass(frozen=True)
class Samples:
    x: np.ndarray
    y: np.ndarray
    row: np.ndarray  # Panel row of each sample, used for purging and per-date scoring.


def make_samples(features: Features, rows: np.ndarray) -> Samples:
    """Stack the universe on the given dates; the target is the rank of the next month's return."""
    usable = features.mask & np.isfinite(features.forward)
    target = rank_across(np.where(usable, features.forward, np.nan), usable)
    picked = usable[rows]
    where, _ = np.nonzero(picked)
    # Double precision: in single, the fitted weights shift slightly with the number of CPU threads.
    x, y = features.cube[rows][picked].astype(float), target[rows][picked].astype(float)
    return Samples(x, y, rows[where])


def rank_ic(prediction: np.ndarray, samples: Samples) -> np.ndarray:
    """Spearman correlation between predicted and realised ranking, one value per date."""
    out = []
    new_date = np.flatnonzero(np.diff(samples.row)) + 1  # Samples are stored date by date.
    for p, y in zip(np.split(prediction, new_date), np.split(samples.y, new_date), strict=True):
        ranked = pd.Series(p).rank().to_numpy()
        out.append(float(np.corrcoef(ranked, y)[0, 1]) if np.ptp(ranked) and np.ptp(y) else 0.0)
    return np.array(out)


def ic_summary(ic: np.ndarray) -> dict[str, float]:
    # Weekly dates share most of their one-month label, so count only independent months.
    independent = max(2.0, len(ic) * WEEK / MONTH)
    spread = float(np.std(ic, ddof=1))
    mean = float(np.mean(ic))
    return {
        "mean_ic": round(mean, 5),
        "t_stat": round(mean / spread * float(np.sqrt(independent)), 3) if spread else 0.0,
        "share_positive": round(float(np.mean(ic > 0)), 4),
    }


def training_rows(panel: Panel, first: str, last: str) -> np.ndarray:
    """Weekly dates in [first, last] whose one-month label also ends by `last`."""
    start, stop = panel.index_of(first), int(np.searchsorted(np.array(panel.dates), last, "right"))
    return np.arange(start, stop - (MONTH + 1), WEEK)


def cross_validate(features: Features) -> dict[str, dict[str, Any]]:
    """Score every candidate on later years it was not trained on, purging overlapping labels."""
    panel = features.panel
    if panel.dates[-1] > TRAIN_END:
        raise ValidationError("Model selection must not see any data after the training period.")
    results: dict[str, dict[str, Any]] = {name: {"by_year": {}} for name in CANDIDATES}
    pooled: dict[str, list[np.ndarray]] = {name: [] for name in CANDIDATES}
    for year in VALIDATION_YEARS:
        train = make_samples(features, training_rows(panel, TRAIN_START, f"{year - 1}-12-31"))
        test = make_samples(features, training_rows(panel, f"{year}-01-01", f"{year}-12-31"))
        if train.row.max() + MONTH + 1 >= test.row.min():
            raise ValidationError("Training labels overlap the validation year.")
        for name, build in CANDIDATES.items():
            ic = rank_ic(build().fit(train.x, train.y).predict(test.x), test)
            pooled[name].append(ic)
            results[name]["by_year"][str(year)] = round(float(ic.mean()), 5)
    for name, parts in pooled.items():
        results[name] |= ic_summary(np.concatenate(parts))
    return results


def choose(results: dict[str, dict[str, Any]]) -> str:
    """Most reliable learned model; the rule stays a baseline and is never selected."""
    return max((n for n in results if n != RULE), key=lambda n: float(results[n]["t_stat"]))


def fit(features: Features, name: str, *, last: str = TRAIN_END) -> Ranker:
    samples = make_samples(features, training_rows(features.panel, TRAIN_START, last))
    ranker: Ranker = CANDIDATES[name]().fit(samples.x, samples.y)
    return ranker


def score(ranker: Ranker, features: Features) -> np.ndarray:
    """Predicted ranking for every company-day in the universe, NaN elsewhere."""
    out = np.full(features.mask.shape, np.nan)
    if features.mask.any():
        out[features.mask] = ranker.predict(features.cube[features.mask])
    return out


def score_retrained_yearly(features: Features, name: str, years: Sequence[int]) -> np.ndarray:
    """Like `score`, but each year trades on a model refitted on everything known before it."""
    out = np.full(features.mask.shape, np.nan)
    dates = features.panel.dates
    # A signal is traded the next session, so the year's last close already uses the new model.
    year_of = np.array([int(d[:4]) for d in (*dates[1:], dates[-1])])
    for year in years:
        here = features.mask & (year_of == year)[:, None]
        out[here] = fit(features, name, last=f"{year - 1}-12-31").predict(features.cube[here])
    return out
