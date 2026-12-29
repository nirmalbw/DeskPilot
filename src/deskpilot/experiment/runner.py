"""Frozen candidate-stream experiment comparing Variants A, B, C, and D.

Protocol guarantees (Section 7):
- One frozen out-of-sample candidate stream from walk-forward LogisticRegression baseline
  (at most 1 candidate per trading date by highest `model_prob`, tie-broken by `symbol`).
- Common reference portfolio evidence (`MarketSnapshot`, masked symbol, cutoff UTC) fed to
  every AI variant so earlier approvals never alter what another reviewer sees.
- Each variant then tracks its own realized portfolio via `run_portfolio_backtest` under
  identical fees, sizing rules, fill logic, and risk limits.
- Primary comparison (predeclared): D minus B in mean daily net portfolio return
  (including cash days), evaluated with paired moving-block bootstrap CIs.
- Rebuttal isolation (exploratory): D minus C.
- Includes equal-weight buy-and-hold benchmark and a predeclared random-filter baseline
  matching Variant D's pass rate to test whether taking fewer trades explains the result.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from deskpilot.agents.cache import AgentCache
from deskpilot.agents.graph import build_decision_graph, run_decision_graph
from deskpilot.agents.providers import (
    AgentProvider,
    FixtureProvider,
    GroqProvider,
    OllamaProvider,
    RecordedReplayProvider,
)
from deskpilot.agents.tools import MarketSnapshot
from deskpilot.contracts import AgentVerdict, Variant, floor_tick, round_paise
from deskpilot.math.fees import DEFAULT_NSE_DELIVERY_FEES, doubled_friction
from deskpilot.math.metrics import equity_curve_metrics, paired_moving_block_bootstrap
from deskpilot.math.sizing import SizingInput, compute_position_size
from deskpilot.research.backtest import (
    BacktestResult,
    _default_friction_per_share,
    run_portfolio_backtest,
)
from deskpilot.research.features import compute_features
from deskpilot.research.synthetic import generate_synthetic_bars
from deskpilot.research.walkforward import run_walkforward


def _git_revision() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out or "uncommitted"
    except (subprocess.SubprocessError, OSError):
        return "uncommitted"


def _file_sha256(path: Path) -> str:
    if not path.exists():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _peak_ram_mb() -> float:
    """Peak memory of this process, read from the OS (tracing allocations tripled the run time)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("others", ctypes.c_size_t * 7),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        get_process = ctypes.windll.kernel32.GetCurrentProcess
        get_process.restype = wintypes.HANDLE
        get_info = ctypes.windll.kernel32.K32GetProcessMemoryInfo
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if not get_info(get_process(), ctypes.byref(counters), counters.cb):
            return 0.0
        return float(counters.PeakWorkingSetSize) / 1024**2
    import resource

    peak = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak / 1024**2 if sys.platform == "darwin" else peak / 1024


def _percentile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    pos = (len(s) - 1) * q
    lo = int(pos)
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return s[lo] + (s[hi] - s[lo]) * frac


def _build_provider(
    provider_name: str,
    *,
    recorded_path: str | None = None,
    model: str | None = None,
) -> AgentProvider:
    if provider_name == "fixture":
        return FixtureProvider()
    if provider_name == "recorded":
        if not recorded_path:
            raise ValueError("recorded_path is required when provider_name='recorded'.")
        return RecordedReplayProvider(recorded_path)
    if provider_name == "ollama":
        return OllamaProvider(model=model) if model else OllamaProvider()
    if provider_name == "groq":
        return GroqProvider(model=model)
    raise ValueError(f"Unsupported provider: {provider_name}")


def _equal_weight_buy_and_hold(
    bars_df: pd.DataFrame,
    window_dates: list[str],
    *,
    starting_cash: float = 100000.0,
) -> dict[str, Any]:
    """Daily-rebalanced cost-free equal-weight benchmark on the exact same session dates."""
    sub = bars_df[bars_df["session_date"].astype(str).isin(set(window_dates))].copy()
    if sub.empty:
        return {"equity_curve": [], "daily_returns": [], "metrics": equity_curve_metrics([])}
    piv = sub.pivot_table(
        index="session_date", columns="symbol", values="close_raw", aggfunc="last"
    ).sort_index()
    piv = piv.ffill()
    day_rets = piv.pct_change().mean(axis=1, skipna=True).fillna(0.0).astype(float).tolist()
    equity = starting_cash
    peak = equity
    curve: list[dict[str, Any]] = []
    for dt, r in zip(piv.index.astype(str).tolist(), day_rets, strict=True):
        equity *= 1.0 + r
        peak = max(peak, equity)
        dd = 0.0 if peak <= 0 else (peak - equity) / peak
        curve.append(
            {
                "session_date": dt,
                "equity": round(equity, 2),
                "drawdown": round(dd, 6),
            }
        )
    return {
        "equity_curve": curve,
        "daily_returns": [round(r, 8) for r in day_rets],
        "metrics": equity_curve_metrics(day_rets),
    }


def _finite_or(value: object, default: float) -> float:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _select_frozen_candidates(
    oos_df: pd.DataFrame,
    bars_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    window_dates: list[str],
    *,
    prob_threshold: float = 0.45,
) -> pd.DataFrame:
    date_set = set(window_dates)
    sub = oos_df[oos_df["session_date"].astype(str).isin(date_set)].copy()
    sub = sub[sub["model_prob"].astype(float) >= prob_threshold].copy()
    if sub.empty:
        return pd.DataFrame()
    # At most one candidate per trading date by highest model_prob, deterministic symbol tie-break.
    sub = sub.sort_values(
        ["session_date", "model_prob", "symbol"],
        ascending=[True, False, True],
    )
    frozen = sub.groupby("session_date", as_index=False).first()
    mom5_list: list[float] = []
    mom20_list: list[float] = []
    vol20_list: list[float] = []
    for row in frozen.to_dict(orient="records"):
        sdate = str(row["session_date"])
        sym = str(row["symbol"])
        # Features never mix symbols, so only this candidate's own bars are needed.
        own_bars = bars_df[bars_df["symbol"].astype(str) == sym]
        feat_cut = compute_features(own_bars, benchmark_df, cutoff_date=sdate)
        match = feat_cut[
            (feat_cut["symbol"].astype(str) == sym)
            & (feat_cut["session_date"].astype(str) == sdate)
        ]
        if match.empty:
            mom5_list.append(0.0)
            mom20_list.append(0.0)
            vol20_list.append(0.015)
        else:
            r0 = match.iloc[-1]
            mom5_list.append(_finite_or(r0.get("mom_5d"), 0.0))
            mom20_list.append(_finite_or(r0.get("mom_20d"), 0.0))
            vol20_list.append(max(0.0, _finite_or(r0.get("vol_20d"), 0.015)))
    frozen["mom_5d"] = mom5_list
    frozen["mom_20d"] = mom20_list
    frozen["vol_20d"] = vol20_list
    return frozen.sort_values(["session_date", "symbol"]).reset_index(drop=True)


def _snapshot_for_candidate(row: dict[str, Any], idx: int) -> MarketSnapshot:
    sdate = str(row["session_date"])
    cutoff = datetime.fromisoformat(f"{sdate}T10:00:00+00:00").astimezone(UTC)
    close_raw = Decimal(str(round(float(row["close_raw"]), 2)))
    atr_val = _finite_or(row.get("atr_14_inr"), 0.0)
    price_cap = floor_tick(round_paise(close_raw * Decimal("1.005")))
    if price_cap <= Decimal("0.10"):
        price_cap = Decimal("0.10")
    stop_dist = max(Decimal("1.00"), round_paise(Decimal(str(atr_val * 1.5))))
    if stop_dist >= price_cap * Decimal("0.20"):
        stop_dist = max(Decimal("0.05"), round_paise(price_cap * Decimal("0.04")))
    stop_price = max(Decimal("0.05"), floor_tick(price_cap - stop_dist))
    friction = _default_friction_per_share(price_cap, stop_price, DEFAULT_NSE_DELIVERY_FEES)
    sizing = compute_position_size(
        SizingInput(
            equity=Decimal("100000.00"),
            cash_available=Decimal("100000.00"),
            risk_fraction=Decimal("0.005"),
            price_cap=price_cap,
            stop_price=stop_price,
            round_trip_friction_per_share=friction,
            exposure_cap_fraction=Decimal("0.10"),
        )
    )
    mom5 = _finite_or(row.get("mom_5d"), 0.0)
    mom20 = _finite_or(row.get("mom_20d"), 0.0)
    vol20 = max(0.0, _finite_or(row.get("vol_20d"), 0.015))
    gap_shock_price = round(float(stop_price) * 0.96, 2)
    return MarketSnapshot(
        snapshot_id=f"exp_{sdate.replace('-', '')}_{idx:03d}",
        masked_symbol=str(row["masked_symbol"]),
        cutoff_utc=cutoff,
        relative_session=0,
        price_cap=price_cap,
        stop_price=stop_price,
        friction_per_share=friction,
        quantity=max(1, sizing.q_final),
        features={
            "momentum_5d": round(mom5, 6),
            "momentum_20d": round(mom20, 6),
            "rolling_vol_20d": round(vol20, 6),
        },
        model_prob=max(0.0, min(1.0, float(row["model_prob"]))),
        adv_20d_shares=150000,
        gap_shock_price=gap_shock_price,
        sector_note=f"Anonymized sector bucket; session index {idx}.",
    )


def _bt_summary(res: BacktestResult) -> dict[str, Any]:
    return {
        "equity_curve": [
            {
                "session_date": p.session_date,
                "equity": float(p.equity),
                "cash": float(p.cash),
                "drawdown": round(p.drawdown, 6),
                "exposure": float(p.gross_exposure),
            }
            for p in res.equity_curve
        ],
        "daily_returns": [round(r, 8) for r in res.daily_returns],
        "metrics": {
            **res.metrics,
            "turnover": float(res.turnover),
            "avg_exposure_fraction": round(res.avg_exposure_fraction, 6),
            "fill_rate": round(res.fill_rate, 6),
            "skipped_entries": res.skipped_entries,
            "trade_count": len(res.trades),
            "candidate_count": res.candidate_count,
            "reconciliation_error_inr": float(res.reconciliation_error),
        },
    }


def _align_returns(bt_a: BacktestResult, bt_b: BacktestResult) -> tuple[list[str], list[float]]:
    map_a = {p.session_date: r for p, r in zip(bt_a.equity_curve, bt_a.daily_returns, strict=True)}
    map_b = {p.session_date: r for p, r in zip(bt_b.equity_curve, bt_b.daily_returns, strict=True)}
    dates = sorted(set(map_a) & set(map_b))
    return dates, [map_a[d] - map_b[d] for d in dates]


def run_experiment(
    *,
    seed: int = 42,
    window_days: int = 40,
    block_length: int = 5,
    n_boot: int = 2000,
    provider_name: str = "fixture",
    model: str | None = None,
    recorded_path: str | None = None,
    out_path: str | None = "artifacts/experiment_latest.json",
    prob_threshold: float = 0.45,
    n_symbols: int = 6,
    n_sessions: int = 220,
) -> dict[str, Any]:
    """Run the reproducible A/B/C/D evaluation cohort and optionally persist JSON artifact."""
    if window_days < 1:
        raise ValueError("window_days must be >= 1.")
    bars_df, bench_df, manifest = generate_synthetic_bars(
        seed=seed, n_symbols=n_symbols, n_sessions=n_sessions
    )
    wf = run_walkforward(
        bars_df,
        bench_df,
        horizon=5,
        holdout_days=30,
        train_min_days=90,
        val_days=25,
        fee_schedule=DEFAULT_NSE_DELIVERY_FEES,
    )
    oos_df = wf["oos_predictions"]
    assert isinstance(oos_df, pd.DataFrame)
    raw_holdout = wf["holdout_dates"]
    assert isinstance(raw_holdout, list)
    holdout_dates = [str(d) for d in raw_holdout]
    holdout_start = holdout_dates[0] if holdout_dates else None
    all_dates = sorted(bars_df["session_date"].astype(str).unique().tolist())
    dev_dates = [d for d in all_dates if holdout_start is None or d < holdout_start]
    oos_dates = sorted(oos_df["session_date"].astype(str).unique().tolist())
    window_dates = oos_dates[-window_days:] if window_days < len(oos_dates) else oos_dates
    candidates = _select_frozen_candidates(
        oos_df, bars_df, bench_df, window_dates, prob_threshold=prob_threshold
    )
    bt_start = window_dates[0]
    bt_end_idx = min(len(dev_dates) - 1, dev_dates.index(window_dates[-1]) + 6)
    bt_dates = [d for d in dev_dates if bt_start <= d <= dev_dates[bt_end_idx]]
    provider = _build_provider(provider_name, recorded_path=recorded_path, model=model)
    cache = AgentCache(":memory:")
    graph = build_decision_graph(provider, cache=cache)

    variant_rows: dict[str, list[dict[str, Any]]] = {v.value: [] for v in Variant}
    telemetry: dict[str, dict[str, Any]] = {}
    decision_records: list[dict[str, Any]] = []

    for v in Variant:
        latencies: list[float] = []
        tokens_in = 0
        tokens_out = 0
        uncached_tokens_in = 0
        uncached_tokens_out = 0
        cache_hits = 0
        fresh_calls = 0
        schema_failures = 0
        provider_failures = 0
        injection_failures = 0
        unsupported_claims = 0
        citation_accs: list[float] = []
        veto_count = 0
        abstain_count = 0
        pass_count = 0
        sys_fail_count = 0

        for idx, row in enumerate(candidates.to_dict(orient="records")):
            snap = _snapshot_for_candidate(row, idx)
            state = run_decision_graph(snap, v, provider, graph=graph)
            verdict = state["final_verdict"]
            status = state["final_status"]

            if verdict == AgentVerdict.PASS:
                pass_count += 1
                row_copy = dict(row)
                row_copy["price_cap"] = float(snap.price_cap)
                row_copy["stop_price"] = float(snap.stop_price)
                row_copy["gap_shock_price"] = snap.gap_shock_price
                variant_rows[v.value].append(row_copy)
            elif status == "SYSTEM_FAILURE":
                sys_fail_count += 1
            elif verdict == AgentVerdict.VETO:
                veto_count += 1
            else:
                abstain_count += 1

            latencies.append(float(state["latency_ms"]))
            tokens_in += int(state["tokens_in"])
            tokens_out += int(state["tokens_out"])
            cache_hits += int(state["cache_hits"])
            fresh_calls += max(0, len(state["trace_records"]) - int(state["cache_hits"]))
            for tr in state["trace_records"]:
                uncached_tokens_in += int(tr.get("uncached_tokens_in", tr.get("tokens_in", 0)))
                uncached_tokens_out += int(tr.get("uncached_tokens_out", tr.get("tokens_out", 0)))
                ekind = str(tr.get("error_kind", "none"))
                if ekind == "injection":
                    injection_failures += 1
                elif ekind == "provider":
                    provider_failures += 1
                elif not tr.get("validation_ok", True):
                    schema_failures += 1
                unsupported_claims += int(tr.get("unsupported_claims", 0))
                if tr.get("citation_accuracy") is not None:
                    citation_accs.append(float(tr["citation_accuracy"]))

            if v in (Variant.B, Variant.C, Variant.D):
                decision_records.append(
                    {
                        "snapshot_id": snap.snapshot_id,
                        "session_date": str(row["session_date"]),
                        "symbol": str(row["symbol"]),
                        "masked_symbol": snap.masked_symbol,
                        "variant": v.value,
                        "verdict": verdict.value,
                        "status": status,
                        "model_prob": round(snap.model_prob or 0.0, 4),
                        "ref_trade_net_ret_5d": round(float(row["ref_trade_net_ret_5d"]), 6),
                        "validation_errors": state["validation_errors"],
                    }
                )

        telemetry[v.value] = {
            "pass_count": pass_count,
            "veto_count": veto_count,
            "valid_abstain_count": abstain_count,
            "system_failure_count": sys_fail_count,
            "coverage": round(pass_count / max(1, len(candidates)), 4),
            "citation_accuracy": round(statistics.fmean(citation_accs), 4)
            if citation_accs
            else (1.0 if v == Variant.A else None),
            "schema_failures": schema_failures,
            "provider_failures": provider_failures,
            "injection_failures": injection_failures,
            "unsupported_claims": unsupported_claims,
            "p50_latency_ms": round(_percentile(latencies, 0.50), 3),
            "p95_latency_ms": round(_percentile(latencies, 0.95), 3),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "uncached_tokens_in": uncached_tokens_in,
            "uncached_tokens_out": uncached_tokens_out,
            "estimated_cost_usd": 0.0 if provider.name in ("fixture", "ollama") else None,
            "cache_hits": cache_hits,
            "fresh_calls": fresh_calls,
        }

    # Restrict backtest bars strictly to bt_dates (identical window with B&H, zero holdout!).
    bt_bars = bars_df[bars_df["session_date"].astype(str).isin(set(bt_dates))].copy()

    def _bt_for_rows(
        rows: list[dict[str, Any]], sched: Any = DEFAULT_NSE_DELIVERY_FEES
    ) -> BacktestResult:
        cdf = (
            pd.DataFrame(rows)
            if rows
            else pd.DataFrame(
                columns=["symbol", "session_date", "model_prob", "price_cap", "stop_price"]
            )
        )
        return run_portfolio_backtest(bt_bars, cdf, fee_schedule=sched)

    bt_results = {v.value: _bt_for_rows(variant_rows[v.value]) for v in Variant}
    bt_doubled = _bt_for_rows(
        variant_rows[Variant.D.value], sched=doubled_friction(DEFAULT_NSE_DELIVERY_FEES)
    )

    # Exposure-matched predeclared random-filter baseline (same pass count as Variant D).
    rng = random.Random(seed)
    all_a_rows = variant_rows[Variant.A.value]
    k_rand = min(len(all_a_rows), len(variant_rows[Variant.D.value]))
    rand_indices = set(rng.sample(range(len(all_a_rows)), k=k_rand)) if k_rand > 0 else set()
    rand_rows = [r for i, r in enumerate(all_a_rows) if i in rand_indices]
    bt_random = _bt_for_rows(rand_rows)

    # Paired moving-block bootstrap CIs on aligned trading dates.
    _, diff_db = _align_returns(bt_results["D"], bt_results["B"])
    _, diff_dc = _align_returns(bt_results["D"], bt_results["C"])
    ci_db = paired_moving_block_bootstrap(
        diff_db, block_length=block_length, n_boot=n_boot, seed=seed
    )
    ci_dc = paired_moving_block_bootstrap(
        diff_dc, block_length=block_length, n_boot=n_boot, seed=seed
    )

    # Candidate-level disagreements & avoided losses / missed winners (D vs B and D vs A).
    by_snap: dict[str, dict[str, dict[str, Any]]] = {}
    for rec in decision_records:
        by_snap.setdefault(rec["snapshot_id"], {})[rec["variant"]] = rec
    disagreements: list[dict[str, Any]] = []
    avoided_losses = 0
    missed_winners = 0
    debate_hurt = 0
    for snap_id, vmap in sorted(by_snap.items()):
        rec_b = vmap.get("B")
        rec_d = vmap.get("D")
        if rec_d is None:
            continue
        ref_ret = float(rec_d["ref_trade_net_ret_5d"])
        if rec_d["verdict"] != "PASS" and rec_d["status"] != "SYSTEM_FAILURE":
            if ref_ret < 0:
                avoided_losses += 1
            elif ref_ret > 0:
                missed_winners += 1
        if rec_b and rec_b["verdict"] != rec_d["verdict"]:
            impact = "neutral"
            if rec_d["verdict"] != "PASS" and rec_b["verdict"] == "PASS" and ref_ret < 0:
                impact = "helped_avoid_loss"
            elif rec_d["verdict"] != "PASS" and rec_b["verdict"] == "PASS" and ref_ret > 0:
                impact = "hurt_missed_winner"
                debate_hurt += 1
            elif rec_d["verdict"] == "PASS" and rec_b["verdict"] != "PASS" and ref_ret < 0:
                impact = "hurt_took_loss"
                debate_hurt += 1
            elif rec_d["verdict"] == "PASS" and rec_b["verdict"] != "PASS" and ref_ret > 0:
                impact = "helped_took_winner"
            disagreements.append(
                {
                    "snapshot_id": snap_id,
                    "session_date": rec_d["session_date"],
                    "masked_symbol": rec_d["masked_symbol"],
                    "b_verdict": rec_b["verdict"],
                    "d_verdict": rec_d["verdict"],
                    "ref_trade_net_ret_5d": ref_ret,
                    "impact": impact,
                    "is_synthetic": True,
                }
            )

    # Incremental count honesty (avoid misleading cost-per-improvement ratios).
    delta_correct = avoided_losses - missed_winners
    b_vs_d_changed = len(disagreements)

    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "is_synthetic": True,
        "provider_name": provider.name,
        "provider_label": (
            "FIXTURE_REPLAY (simulated deterministic agent responses — local LLM run pending)"
            if provider.name == "fixture"
            else provider.name.upper()
        ),
        "is_simulated": provider.is_simulated,
        "disclaimer": (
            "Synthetic daily bars and simulated agent outputs are used for reproducible "
            "pipeline verification. Never present synthetic returns as real market returns. "
            "Real-money execution is disabled."
        ),
        "manifest": {
            "seed": seed,
            "code_revision": _git_revision(),
            "uv_lock_sha256": _file_sha256(Path("uv.lock")),
            "dataset_sha256": manifest.get("sha256", ""),
            "window_start": window_dates[0],
            "window_end": window_dates[-1],
            "window_days": len(window_dates),
            "bt_start": bt_dates[0],
            "bt_end": bt_dates[-1],
            "bt_days": len(bt_dates),
            "holdout_start": holdout_start,
            "holdout_overlap_days": sum(
                1 for d in bt_dates if holdout_start and d >= holdout_start
            ),
            "prob_threshold": prob_threshold,
            "candidate_count": len(candidates),
            "block_length": block_length,
            "block_length_rationale": (
                "Matches the 5-session holding horizon overlap."
                if block_length == 5
                else f"User-configured moving-block length ({block_length} sessions)."
            ),
            "n_boot": n_boot,
            "risk_free_annual": 0.06,
            "sessions_per_year": 252,
            "peak_ram_mb": round(_peak_ram_mb(), 2),
        },
        "model_baselines": wf["model_metrics"],
        "variants": {k: _bt_summary(v) for k, v in bt_results.items()},
        "doubled_friction_d": _bt_summary(bt_doubled),
        "equal_weight_buy_and_hold": _equal_weight_buy_and_hold(bt_bars, bt_dates),
        "random_filter_baseline": _bt_summary(bt_random),
        "telemetry": telemetry,
        "primary_comparison": {
            "label": "D - B (mean daily net portfolio return, incl. cash days)",
            "predeclared": True,
            **ci_db,
            "spans_zero": bool(ci_db["ci_low"] <= 0.0 <= ci_db["ci_high"]),
        },
        "rebuttal_comparison": {
            "label": "D - C (isolating single rebuttal round)",
            "predeclared": False,
            **ci_dc,
            "spans_zero": bool(ci_dc["ci_low"] <= 0.0 <= ci_dc["ci_high"]),
        },
        "candidate_outcomes": {
            "avoided_losses_d": avoided_losses,
            "missed_winners_d": missed_winners,
            "net_avoided_minus_missed": delta_correct,
            "d_vs_b_disagreements": b_vs_d_changed,
            "debate_hurt_count": debate_hurt,
            "cost_per_improvement_note": (
                "Counts reported directly; ratio omitted because incremental gain is <= 0 or "
                "inference spend is ₹0 (offline/local)."
                if delta_correct <= 0 or provider.name in ("fixture", "ollama")
                else "Verify cost per net improvement against Groq console usage/billing."
            ),
        },
        "disagreements": disagreements[:25],
    }

    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(report, indent=2), encoding="utf-8")

    return report
