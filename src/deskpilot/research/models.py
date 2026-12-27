"""Baseline probability models and calibration reporting for daily equity signals."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from deskpilot.math.metrics import brier_score, reliability_bins
from deskpilot.research.features import FEATURE_COLS


def _positive_rate(y: np.ndarray) -> float:
    if len(y) == 0:
        return 0.5
    return float(np.mean(y))


def _sigmoid(z: np.ndarray) -> np.ndarray:
    clipped = np.clip(z, -20.0, 20.0)
    return np.asarray(1.0 / (1.0 + np.exp(-clipped)), dtype=float)


class ConstantFrequencyBaseline:
    """Predicts the training-window positive base rate."""

    def __init__(self) -> None:
        self.prob_: float = 0.5

    def fit(self, X: pd.DataFrame, y: pd.Series) -> ConstantFrequencyBaseline:
        self.prob_ = _positive_rate(y.to_numpy(dtype=float))
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        return np.full(len(X), self.prob_, dtype=float)


class MomentumRuleBaseline:
    """Transparent momentum + relative-strength rule anchored to the training base rate."""

    def __init__(self) -> None:
        self.logit_base_: float = 0.0

    def fit(self, X: pd.DataFrame, y: pd.Series) -> MomentumRuleBaseline:
        base = min(0.95, max(0.05, _positive_rate(y.to_numpy(dtype=float))))
        self.logit_base_ = math.log(base / (1.0 - base))
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        m5 = X["mom_5d"].fillna(0.0).to_numpy(dtype=float)
        m20 = X["mom_20d"].fillna(0.0).to_numpy(dtype=float)
        rs20 = X["rel_strength_20d"].fillna(0.0).to_numpy(dtype=float)
        score = self.logit_base_ + 4.0 * m5 + 2.0 * m20 + 2.0 * rs20
        return np.clip(_sigmoid(score), 0.0, 1.0)


class LogisticBaseline:
    """Median-imputed, standardized L2 logistic regression with optional Platt calibration."""

    def __init__(self, *, calibrate: bool = False, seed: int = 42) -> None:
        self.calibrate = calibrate
        self.seed = seed
        self._const_prob: float | None = None
        self._estimator: Pipeline | CalibratedClassifierCV | None = None

    def fit(self, X: pd.DataFrame, y: pd.Series) -> LogisticBaseline:
        y_arr = y.to_numpy(dtype=int)
        classes, counts = np.unique(y_arr, return_counts=True)
        if len(classes) < 2:
            self._const_prob = float(classes[0]) if len(classes) == 1 else 0.5
            self._estimator = None
            return self

        self._const_prob = None
        pipe = Pipeline(
            [
                ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
                ("scaler", StandardScaler()),
                ("clf", LogisticRegression(C=0.5, max_iter=500, random_state=self.seed)),
            ]
        )
        feats = X[FEATURE_COLS]
        if self.calibrate and int(counts.min()) >= 15:
            est: Pipeline | CalibratedClassifierCV = CalibratedClassifierCV(
                pipe, method="sigmoid", cv=TimeSeriesSplit(n_splits=3)
            )
            est.fit(feats, y_arr)
            self._estimator = est
        else:
            pipe.fit(feats, y_arr)
            self._estimator = pipe
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        if self._const_prob is not None or self._estimator is None:
            return np.full(len(X), self._const_prob if self._const_prob is not None else 0.5)
        probs = np.asarray(self._estimator.predict_proba(X[FEATURE_COLS]), dtype=float)
        return np.clip(probs[:, 1], 0.0, 1.0)


class GradientBoostingBaseline:
    """Shallow regularized histogram gradient boosting baseline (handles NaNs natively)."""

    def __init__(self, *, seed: int = 42) -> None:
        self.seed = seed
        self._const_prob: float | None = None
        self._estimator: HistGradientBoostingClassifier | None = None

    def fit(self, X: pd.DataFrame, y: pd.Series) -> GradientBoostingBaseline:
        y_arr = y.to_numpy(dtype=int)
        classes = np.unique(y_arr)
        if len(classes) < 2:
            self._const_prob = float(classes[0]) if len(classes) == 1 else 0.5
            self._estimator = None
            return self

        self._const_prob = None
        est = HistGradientBoostingClassifier(
            max_depth=3, max_iter=60, learning_rate=0.05, random_state=self.seed
        )
        est.fit(X[FEATURE_COLS], y_arr)
        self._estimator = est
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        if self._const_prob is not None or self._estimator is None:
            return np.full(len(X), self._const_prob if self._const_prob is not None else 0.5)
        probs = np.asarray(self._estimator.predict_proba(X[FEATURE_COLS]), dtype=float)
        return np.clip(probs[:, 1], 0.0, 1.0)


def evaluate_predictions(
    y_true: list[int],
    y_prob: list[float],
    *,
    n_bins: int = 5,
) -> dict[str, object]:
    """Return Brier score and populated reliability bins via `deskpilot.math.metrics`."""
    return {
        "n_obs": len(y_true),
        "brier_score": brier_score(y_true, y_prob),
        "reliability_bins": reliability_bins(y_true, y_prob, n_bins=n_bins),
    }


__all__ = [
    "FEATURE_COLS",
    "ConstantFrequencyBaseline",
    "GradientBoostingBaseline",
    "LogisticBaseline",
    "MomentumRuleBaseline",
    "evaluate_predictions",
]
