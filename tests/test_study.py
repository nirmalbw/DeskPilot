"""The market study must not see the future, invent skill, or miscount money."""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.linear_model import Ridge

from deskpilot.api.app import create_app
from deskpilot.cli import main
from deskpilot.contracts import Side, ValidationError
from deskpilot.math.fees import doubled_friction, estimate_order_fees
from deskpilot.study import evaluate, factors, model, pipeline, simulate
from deskpilot.study.data import Panel, build_panel, load_panel


def make_panel(
    first: str, last: str, companies: int = 40, *, seed: int = 1, skill: float = 0.0
) -> Panel:
    """Random prices. With `skill`, each company keeps its own drift, so history predicts."""
    rng = np.random.default_rng(seed)
    dates = [str(d)[:10] for d in pd.bdate_range(first, last)]
    shape = (len(dates), companies)
    drift = np.linspace(-skill, skill, companies)
    overnight = rng.normal(0, 0.006, shape)
    intraday = rng.normal(0, 0.014, shape) + drift
    close = 100 * np.exp(np.cumsum(overnight + intraday, axis=0))
    open_ = close / np.exp(intraday)
    fields: dict[str, Any] = {
        "open": open_,
        "high": np.maximum(open_, close) * 1.004,
        "low": np.minimum(open_, close) * 0.996,
        "close": close,
        "raw_close": np.full(shape, 0.0) + close * np.linspace(5, 60, companies),
        "turnover": np.exp(rng.normal(18, 0.4, shape) + np.linspace(0, 2, companies)),
    }
    # Company 3 fails for good, company 5 is suspended for a while, company 7 lists late.
    gaps = [(slice(int(len(dates) * 0.7), None), 3), (slice(300, 345), 5), (slice(0, 280), 7)]
    for matrix in fields.values():
        for gap in gaps:
            matrix[gap] = np.nan
    normal = np.isfinite(fields["close"])
    names = [f"S{i:02d}" for i in range(companies)]
    return Panel(dates, names, normal=normal, **{k: v.astype(float) for k, v in fields.items()})


def with_new_future(panel: Panel, row: int) -> Panel:
    """Same history up to `row`, completely different prices afterwards."""
    rng = np.random.default_rng(99)
    fields = {}
    for name in ("open", "high", "low", "close", "raw_close", "turnover"):
        matrix = getattr(panel, name).copy()
        matrix[row + 1 :] *= np.exp(rng.normal(0, 0.8, matrix[row + 1 :].shape))
        fields[name] = matrix
    return Panel(panel.dates, panel.symbols, normal=panel.normal, **fields)


def test_changing_the_future_changes_no_past_signal_or_membership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(factors, "UNIVERSE_SIZE", 25)
    panel, cut = make_panel("2010-01-01", "2013-06-30"), 600
    other = with_new_future(panel, cut)
    before, after = (factors.universe_mask(p, size=25) for p in (panel, other))
    assert before[cut].sum() == 25
    np.testing.assert_array_equal(before[: cut + 1], after[: cut + 1])
    ours, theirs = factors.signal_cube(panel, before), factors.signal_cube(other, after)
    np.testing.assert_allclose(ours[: cut + 1], theirs[: cut + 1], atol=1e-6)
    assert not np.allclose(ours[cut + 30], theirs[cut + 30], equal_nan=True)  # The test can fail.


def test_the_trained_model_cannot_see_past_its_last_training_date() -> None:
    panel = make_panel("2010-01-01", "2014-12-31", skill=0.0004)
    last = "2013-12-31"
    cut = panel.index_of("2014-01-01") - 1
    rows = model.training_rows(panel, model.TRAIN_START, last)
    assert rows[-1] + 1 + factors.MONTH <= cut  # The final label is already known by `last`.
    weights = [
        model.fit(model.Features.of(p), "ridge", last=last).coef_  # type: ignore[attr-defined]
        for p in (panel, with_new_future(panel, cut), panel.until(last))
    ]
    np.testing.assert_allclose(weights[0], weights[1], atol=1e-9)
    np.testing.assert_allclose(weights[0], weights[2], atol=1e-9)


def test_model_selection_refuses_to_run_on_later_years() -> None:
    features = model.Features.of(make_panel("2018-06-01", "2020-03-31"))
    with pytest.raises(ValidationError, match="must not see any data after"):
        model.cross_validate(features)


@pytest.mark.parametrize(("skill", "finds_it"), [(0.0, False), (0.0015, True)])
def test_ranking_finds_planted_skill_and_invents_none(skill: float, finds_it: bool) -> None:
    # Pure noise over 60 companies and 24 independent months averages 0 +/- 0.027.
    features = model.Features.of(make_panel("2010-01-01", "2015-12-31", 60, skill=skill))
    score = model.score(model.fit(features, "ridge", last="2013-12-31"), features)
    quality = evaluate.ranking_quality(features, score, "2014-01-01", "2015-12-31")
    if finds_it:
        assert quality["verdict"] == "better" and quality["mean_ic"] > 0.15
        assert quality["month_ahead_gap_by_tenth"][-1] > quality["month_ahead_gap_by_tenth"][0]
    else:
        assert abs(quality["mean_ic"]) < 0.1


@pytest.mark.parametrize("schedule", [simulate.STUDY_FEES, doubled_friction(simulate.STUDY_FEES)])
def test_fast_fees_equal_the_exact_fee_function(schedule: Any) -> None:
    notional = np.array([0.0, 1_234.5, 50_000.0, 987_654.0])
    for side in Side:
        exact = [
            float(estimate_order_fees(side, int(n > 0), Decimal(str(n)), schedule))
            for n in notional
        ]
        np.testing.assert_allclose(simulate.order_fees(notional, side, schedule), exact, atol=0.006)


def slow_ledger(
    panel: Panel, score: np.ndarray, signals: np.ndarray, last_row: int, policy: simulate.Policy
) -> list[float]:
    """Same rules as `simulate`, written separately as a plain day-by-day ledger."""
    assert policy.fees is not None
    slip = float(policy.fees.slippage_bps) / 10_000

    def fee(side: Side, value: float) -> float:
        return float(estimate_order_fees(side, 1, Decimal(repr(value)), policy.fees))

    def last_close(row: int, name: int) -> tuple[float, int]:
        while not np.isfinite(panel.close[row, name]):
            row -= 1
        return float(panel.close[row, name]), row

    cash, book, equity = policy.capital_inr, dict[int, float](), []
    for row in range(int(signals[0]) + 1, last_row + 1):
        if row - 1 in set(signals.tolist()):
            known = [n for n in range(len(panel.symbols)) if np.isfinite(score[row - 1, n])]
            ranked = sorted(known, key=lambda n: (-score[row - 1, n], n))

            def trades(name: int, row: int = row) -> bool:
                return bool(panel.high[row, name] > panel.low[row, name])

            def price(name: int, row: int = row) -> float:
                at_open = float(panel.open[row, name])
                return at_open if np.isfinite(at_open) else last_close(row, name)[0]

            for name in list(book):
                if row - last_close(row, name)[1] >= policy.every:
                    cash += book.pop(name) * price(name) * (1 - policy.vanished_haircut)
                elif name not in ranked[: policy.keep_rank] and trades(name):
                    value = book.pop(name) * price(name) * (1 - slip)
                    cash += value - fee(Side.SELL, value)
            slots = policy.holdings - len(book)
            wanted = [n for n in ranked if n not in book][:slots]
            worth = cash + sum(units * price(n) for n, units in book.items())
            budget = min(worth / policy.holdings, cash / slots) * 0.995 if slots else 0.0
            for name in wanted:
                if not trades(name):
                    continue
                scale = float(panel.raw_close[row, name] / panel.close[row, name])
                shares = budget // (price(name) * scale * (1 + slip))
                if shares:
                    value = shares * price(name) * scale * (1 + slip)
                    cash -= value + fee(Side.BUY, value)
                    book[name] = shares * scale
        equity.append(cash + sum(units * last_close(row, n)[0] for n, units in book.items()))
    return equity


@pytest.mark.parametrize("haircut", [0.0, 1.0])
def test_simulation_matches_an_independent_ledger(haircut: float) -> None:
    panel = make_panel("2010-01-01", "2013-12-31", seed=4)
    mask = factors.universe_mask(panel)
    noise = np.random.default_rng(3).normal(size=mask.shape).cumsum(axis=0)
    # Hold company 3 until it stops trading. Try to sell company 10 while it is locked at one price.
    locked = panel.index_of("2012-03-01")
    panel.high[locked : locked + 25, 10] = panel.low[locked : locked + 25, 10]
    noise[:, 3] = noise[:locked, 10] = 1e3
    noise[locked:, 10] = -1e3
    score = np.where(mask, noise, np.nan)
    last_row = len(panel.dates) - 1
    signals = simulate.signal_rows(300, last_row)
    policy = simulate.Policy(holdings=8, keep_rank=14, vanished_haircut=haircut)
    run = simulate.simulate(simulate.Market.of(panel), score, signals, last_row, policy)
    assert run.vanished >= 1 and run.unfilled >= 1  # The awkward cases really happen here.
    np.testing.assert_allclose(
        run.equity, slow_ledger(panel, score, signals, last_row, policy), 1e-5
    )
    assert np.prod(1 + run.returns) == pytest.approx(run.equity[-1] / policy.capital_inr)


def test_equal_weight_benchmark_by_hand() -> None:
    close = np.array([[10, 10], [11, 9], [12, 9], [12, 18]], dtype=float)
    open_ = np.array([[10, 10], [10, 10], [12, 8], [12, 12]], dtype=float)
    panel = Panel(
        ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06"],
        ["A", "B"],
        open=open_,
        high=np.maximum(open_, close) + 1,
        low=np.minimum(open_, close) - 1,
        close=close,
        raw_close=close,
        turnover=close,
        normal=np.ones_like(close, dtype=bool),
    )
    daily = simulate.equal_weight_returns(
        simulate.Market.of(panel), np.ones_like(close, dtype=bool), np.array([0, 1]), 3
    )
    # Bought at 10 and 10, worth (1.1 + 0.9) / 2 at the close. Reset at the next open, when the
    # pair is worth (1.2 + 0.8) / 2, then held from 12 and 8 to 9 / 8 and later 18 / 8.
    np.testing.assert_allclose(np.cumprod(1 + daily), [1.0, (1 + 9 / 8) / 2, (1 + 18 / 8) / 2])


def write_raw(path: Path) -> None:
    """Exchange rows with every trap the cleaner must handle. Closes are flat unless stated."""
    days = pd.bdate_range("2012-01-02", periods=160)
    rows: list[dict[str, Any]] = []

    def add(symbol: str, isin: str, prices: list[tuple[int, float, float]], **extra: Any) -> None:
        previous = prices[0][1]
        for day, open_, close in prices:
            rows.append(
                {
                    "trade_date": days[day].date(),
                    "symbol": symbol,
                    "series": "EQ",
                    "isin": isin,
                    "open": open_,
                    "high": max(open_, close) * 1.01,
                    "low": min(open_, close) * 0.99,
                    "close": close,
                    "previous_close": previous,
                    "turnover": 1e7,
                    "factor": 1.0,
                }
                | extra
            )
            previous = close

    flat = range(160)
    add("STEADY", "INE001A01010", [(d, 100, 100) for d in flat])
    # A 1:2 split the archive missed: the opening price itself halves.
    add("SPLIT", "INE002A01010", [(d, 200, 200) if d < 80 else (d, 100, 104) for d in flat])
    # A genuine crash: opens 15% lower, inside the exchange's band, then falls 60% on the day.
    add("CRASH", "INE003A01010", [(d, 100, 100) if d < 80 else (d, 85, 40) for d in range(81)])
    # Renamed before ISINs were recorded: linked by the closing price carried over.
    add("OLDNAME", "", [(d, 50, 51) for d in range(80)])
    add("NEWNAME", "INE004A01010", [(d, 51, 51) for d in range(80, 160)])
    add("GOLDFUND", "INF005A01010", [(d, 30, 30) for d in flat])
    add("STEADY-RE", "INE001A20010", [(d, 5, 5) for d in flat])
    pd.DataFrame(rows).to_parquet(path)


def test_cleaning_keeps_failures_and_repairs_renames_and_splits(tmp_path: Path) -> None:
    write_raw(tmp_path / "raw.parquet")
    quality = build_panel(tmp_path / "raw.parquet", tmp_path / "panel.parquet")
    panel = load_panel(tmp_path / "panel.parquet")
    assert panel.symbols == ["CRASH", "NEWNAME", "SPLIT", "STEADY"]
    close = dict(zip(panel.symbols, panel.close.T, strict=True))
    assert close["SPLIT"][80] / close["SPLIT"][79] == pytest.approx(1.04)  # Only the day's move.
    assert close["CRASH"][80] / close["CRASH"][79] == pytest.approx(0.40)  # The loss stays.
    assert np.isnan(close["CRASH"][81:]).all()
    assert np.isfinite(close["NEWNAME"]).all()
    assert np.nanmax(np.abs(np.diff(close["NEWNAME"]))) == pytest.approx(0, abs=1e-4)
    assert quality["corporate_actions_inferred"] == 1 and quality["renames_linked_by_price"] == 1
    assert quality["companies_kept_no_longer_trading"] == 1
    assert panel.until(panel.dates[50]).close.shape[0] == 51


@pytest.fixture(scope="module")
def study_dirs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path]]:
    """A complete miniature study on random prices: freeze, then open the test years."""
    data, out = tmp_path_factory.mktemp("data"), tmp_path_factory.mktemp("out")
    panel = make_panel("2009-01-01", "2021-06-30", 30)
    stacked = {
        name: getattr(panel, name).ravel()
        for name in ("open", "high", "low", "close", "raw_close", "turnover", "normal")
    }
    index = pd.MultiIndex.from_product([panel.dates, panel.symbols], names=["date", "symbol"])
    pd.DataFrame(stacked, index=index).dropna().reset_index().to_parquet(data / "panel.parquet")
    level = pd.DataFrame({n: np.nanmean(panel.close, axis=1) for n in ("nifty50", "nifty500")})
    level.set_index(pd.Index(panel.dates)).to_parquet(data / "indices.parquet")
    (data / "quality.json").write_text('{"source": "random numbers"}', encoding="utf-8")
    small = {
        model.RULE: model.MomentumRule,
        "ridge": model.CANDIDATES["ridge"],
        "blend": lambda: model.Blend(Ridge(alpha=1000.0), model._boosted(4, 10, 0.1)),
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(model, "CANDIDATES", small)
        patch.setattr(model, "VALIDATION_YEARS", (2018, 2019))
        pipeline.freeze(data, out)
        pipeline.run_test(data, out)
        yield data, out


def test_the_study_reproduces_and_logs_a_single_opening(study_dirs: tuple[Path, Path]) -> None:
    data, out = study_dirs
    first = pipeline.load_result(out)
    again = pipeline.run_test(data, out)
    assert json.loads(json.dumps(again["test"])) == first["test"]
    assert again["protocol"]["times_test_years_opened"] == 1
    assert first["test"]["period"]["first"].startswith("2020-01")
    assert first["test"]["bias_lab"][0]["key"] == "honest"
    assert first["test"]["ranking_test"]["verdict"] == "unclear"  # Random prices hold no skill.


def test_a_changed_design_cannot_reach_the_test_years(
    study_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, out = study_dirs
    monkeypatch.setattr(factors, "MIN_PRICE_INR", 50.0)
    with pytest.raises(ValidationError, match="design changed after freezing"):
        pipeline.run_test(data, out)
    with pytest.raises(ValidationError, match="needs --reason"):
        pipeline.freeze(data, out)


def test_study_is_served_by_the_api_and_printed_by_the_cli(
    study_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _, out = study_dirs
    app = create_app("sqlite:///:memory:", study_artifact=str(out / pipeline.RESULT_FILE))
    assert TestClient(app).get("/api/study").json()["test"]["results"]["model"]
    missing = create_app("sqlite:///:memory:", study_artifact=str(out / "nothing.json"))
    assert TestClient(missing).get("/api/study").status_code == 404
    monkeypatch.setattr(pipeline.load_result, "__defaults__", (out,))
    assert main(["study", "show"]) == 0
    assert "Money test" in capsys.readouterr().out


def test_the_documents_quote_the_published_result() -> None:
    root = Path(__file__).parents[1]
    test = pipeline.load_result(root / "artifacts")["test"]
    rows = {
        "Trained model, after costs": test["results"]["model"],
        "Average of the same 200 stocks, no costs": test["results"]["average"],
        "Momentum rule, after costs": next(
            r for r in test["robustness"] if r["key"] == "momentum_rule"
        ),
    }
    gap, ladder = test["money_test"], test["after_the_fact"]["bias_ladder"]
    readme = (root / "README.md").read_text(encoding="utf-8")
    page = (root / "docs/market_study.md").read_text(encoding="utf-8")
    for label, r in rows.items():
        yearly, sharpe, drop = f"{r['yearly_return']:.1%}", r["sharpe"], f"−{r['worst_drop']:.1%}"
        assert f"| {label} | {yearly} | {sharpe:.2f} | {drop} |" in readme
        assert f"| {label} | {yearly} | {r['volatility']:.1%} | {sharpe:.2f} | {drop} |" in page
    for text in (readme, page):
        assert f"−{-gap['low']:.1%} to +{gap['high']:.1%}" in text
        assert f"{ladder[-1]['yearly_return']:.1%}" in text
    early = {step["key"]: f"{step['early_picks_not_yet_large']:.0%}" for step in ladder}
    assert f"{early['train_on_todays_list']} of its picks" in page
    assert f"rises to {early['train_on_test_years']}" in page
