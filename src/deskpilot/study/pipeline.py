"""Lock the study design on 2010-2019 data, then judge it on 2020 onwards.

The test years only mean something if nothing is tuned on them. `freeze` therefore hashes every
choice first, and `run_test` refuses to run if any choice, or the training data, has changed since.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from deskpilot.contracts import DeskPilotError, ValidationError, utc_now
from deskpilot.study import factors, model
from deskpilot.study.crosscheck import compare_with_upstox, fetch_indices, sample_survivors
from deskpilot.study.data import LIQUIDITY_SESSIONS, build_panel, fetch_raw, load_panel
from deskpilot.study.evaluate import BOOTSTRAPS, QUARTER_WEEKS, SEED, evaluate
from deskpilot.study.simulate import Policy

DATA_DIR = Path("data/licensed/nse")  # Git-ignored: the archive may not be redistributed.
OUT_DIR = Path("artifacts")
PROTOCOL_FILE = "market_study_protocol.json"
RESULT_FILE = "market_study.json"

TEST_START = "2020-01-01"
REHEARSAL_TRAIN_END, REHEARSAL_START = "2013-12-31", "2014-01-01"
CROSSCHECK_COMPANIES = 150
DISCLOSURE = (
    "Historical simulation on real NSE prices, after estimated costs and before tax and dividends. "
    "It is not a live track record, a forecast, or investment advice."
)


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=1, ensure_ascii=False, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _read(path: Path, hint: str) -> dict[str, Any]:
    if not path.exists():
        raise ValidationError(f"{path} not found. {hint}")
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _indices(data_dir: Path) -> pd.DataFrame:
    frame = pd.read_parquet(data_dir / "indices.parquet")
    frame.index = frame.index.astype(str)
    return frame


def fetch(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Download the archive, build the panel, and check it against a second source."""
    raw = data_dir / "raw.parquet"
    if not raw.exists():
        fetch_raw(data_dir)
    quality = build_panel(raw, data_dir / "panel.parquet")
    raw.unlink()  # The panel holds everything the study needs in a third of the space.
    panel = load_panel(data_dir / "panel.parquet")
    fetch_indices(panel.dates[0], panel.dates[-1]).to_parquet(data_dir / "indices.parquet")
    quality["panel_sha256"] = panel.sha256()
    quality["second_source"] = compare_with_upstox(
        panel, sample_survivors(panel, CROSSCHECK_COMPANIES)
    )
    _write(data_dir / "quality.json", quality)
    return quality


def design() -> dict[str, Any]:
    """Every choice that could be tuned. Its hash reveals any change made after freezing."""
    policy = Policy()
    assert policy.fees is not None
    return {
        "training_period": [model.TRAIN_START, model.TRAIN_END],
        "test_start": TEST_START,
        "universe": {
            "companies": factors.UNIVERSE_SIZE,
            "chosen_by": f"median traded value over the past {LIQUIDITY_SESSIONS} sessions",
            "min_price_inr": factors.MIN_PRICE_INR,
            "min_sessions_in_past_year": factors.MIN_SESSIONS,
        },
        "signals": dict(factors.SIGNALS),
        "label": f"rank of the next-open return over the following {factors.MONTH} sessions",
        "candidates": {n: " ".join(repr(b()).split()) for n, b in model.CANDIDATES.items()},
        "chosen_by": "highest t-statistic of the weekly rank correlation in validation",
        "validation_years": list(model.VALIDATION_YEARS),
        "portfolio": {
            "holdings": policy.holdings,
            "keep_until_rank": policy.keep_rank,
            "rebalance_every_sessions": policy.every,
            "capital_inr": policy.capital_inr,
            "fees": policy.fees.model_dump(mode="json"),
        },
        "headline_tests": {
            "ranking_test": "mean weekly rank correlation with next month's returns, 95% range",
            "money_test": "yearly growth after costs relative to the cost-free average, 95% range",
        },
        "ranges": {
            "method": "moving-block bootstrap",
            "resamples": BOOTSTRAPS,
            "seed": SEED,
            "ranking_block_weeks": QUARTER_WEEKS,
            "money_block_sessions": factors.MONTH,
        },
    }


def design_sha256(choices: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(choices, sort_keys=True).encode()).hexdigest()


def freeze(
    data_dir: Path = DATA_DIR, out_dir: Path = OUT_DIR, *, reason: str | None = None
) -> dict[str, Any]:
    """Pick the model using 2010-2019 only and record the design before the test is opened."""
    path = out_dir / PROTOCOL_FILE
    openings: list[dict[str, Any]] = _read(path, "")["openings"] if path.exists() else []
    if openings and not reason:
        raise ValidationError(
            "The test years were already opened. Freezing again needs --reason, which is published."
        )
    panel = load_panel(data_dir / "panel.parquet").until(model.TRAIN_END)
    features = model.Features.of(panel)
    validation = model.cross_validate(features)
    chosen = model.choose(validation)
    indices = _indices(data_dir)
    rehearsal = evaluate(
        features,
        chosen,
        train_last=REHEARSAL_TRAIN_END,
        test_first=REHEARSAL_START,
        indices=indices[indices.index <= model.TRAIN_END],
    )
    weights = getattr(model.fit(features, chosen), "coef_", None)
    choices = design()
    protocol = {
        "frozen_at": utc_now().isoformat(timespec="seconds"),
        "reason": reason or "First freeze, before any result after 2019 was computed.",
        "design_sha256": design_sha256(choices),
        "design": choices,
        "training_data_sha256": panel.sha256(),
        "validation": validation,
        "chosen_model": chosen,
        "weights": None
        if weights is None
        else {n: round(float(w), 6) for n, w in zip(factors.SIGNALS, weights, strict=True)},
        # Same years that picked the model, so these numbers flatter it. They debugged the code.
        "rehearsal": {
            k: rehearsal[k] for k in ("period", "ranking_test", "money_test", "results", "bias_lab")
        },
        "openings": openings,
    }
    _write(path, protocol)
    return protocol


def run_test(data_dir: Path = DATA_DIR, out_dir: Path = OUT_DIR) -> dict[str, Any]:
    """Judge the frozen design on the test years."""
    path = out_dir / PROTOCOL_FILE
    protocol = _read(path, "Run `deskpilot study freeze` first.")
    digest = design_sha256(design())
    if digest != protocol["design_sha256"]:
        raise ValidationError("The design changed after freezing. Run `deskpilot study freeze`.")
    panel = load_panel(data_dir / "panel.parquet")
    if panel.until(model.TRAIN_END).sha256() != protocol["training_data_sha256"]:
        raise ValidationError("The training data differs from the data the design was frozen on.")
    if not any(o["design_sha256"] == digest for o in protocol["openings"]):
        # Logged before the result exists, so even a crashed attempt stays on the record.
        opened = {"opened_at": utc_now().isoformat(timespec="seconds"), "design_sha256": digest}
        protocol["openings"].append(opened)
        _write(path, protocol)

    test = evaluate(
        model.Features.of(panel),
        protocol["chosen_model"],
        train_last=model.TRAIN_END,
        test_first=TEST_START,
        indices=_indices(data_dir),
    )
    for name, frozen in (protocol["weights"] or {}).items():
        if abs(test["weights"][name] - frozen) > 1e-5:
            raise DeskPilotError("Later data changed what the model learned from the past: a leak.")
    data = _read(data_dir / "quality.json", "Run `deskpilot study fetch` first.")
    if second := data.get("second_source"):
        second["largest_disagreements"] = second["largest_disagreements"][:10]
    result = {
        "schema_version": 1,
        "generated_at": utc_now().isoformat(timespec="seconds"),
        "disclosure": DISCLOSURE,
        "data": data,
        "protocol": {
            k: protocol[k]
            for k in ("frozen_at", "design_sha256", "design", "validation", "chosen_model")
        }
        | {"times_test_years_opened": len(protocol["openings"])},
        "test": test,
        "rehearsal": protocol["rehearsal"],
    }
    _write(out_dir / RESULT_FILE, result)
    return result


def load_result(out_dir: Path = OUT_DIR) -> dict[str, Any]:
    return _read(out_dir / RESULT_FILE, "Run `deskpilot study test` first.")


def describe(result: dict[str, Any]) -> str:
    """Plain-text summary for the terminal."""
    test, period = result["test"], result["test"]["period"]
    ranking, money = test["ranking_test"], test["money_test"]
    lines = [
        f"Trained until {period['trained_until']}, tested {period['first']} to {period['last']} "
        f"on {period['companies']} companies.",
        f"Ranking test ({ranking['verdict']}): correlation {ranking['mean_ic']:+.3f} "
        f"[{ranking['low']:+.3f}, {ranking['high']:+.3f}]",
        f"Money test ({money['verdict']}): {money['yearly_gap']:+.1%} a year against the average "
        f"stock [{money['low']:+.1%}, {money['high']:+.1%}]",
        f"{'':18}{'per year':>9}{'swings':>9}{'Sharpe':>8}{'worst drop':>12}",
    ]
    baseline = next(r for r in test["robustness"] if r["key"] == "momentum_rule")
    for name, r in (test["results"] | {"momentum_rule": baseline}).items():
        lines.append(
            f"{name:18}{r['yearly_return']:>9.1%}{r['volatility']:>9.1%}{r['sharpe']:>8.2f}"
            f"{-r['worst_drop']:>12.1%}"
        )
    return "\n".join([*lines, result["disclosure"]])
