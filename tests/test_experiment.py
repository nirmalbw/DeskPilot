"""Tests for the frozen A/B/C/D experiment harness."""

from __future__ import annotations

from pathlib import Path

from deskpilot.experiment.runner import run_experiment


def test_experiment_runner_reproducible_and_complete(tmp_path: Path) -> None:
    out1 = tmp_path / "exp1.json"
    out2 = tmp_path / "exp2.json"
    r1 = run_experiment(seed=42, window_days=25, n_boot=300, out_path=str(out1), n_sessions=180)
    r2 = run_experiment(seed=42, window_days=25, n_boot=300, out_path=str(out2), n_sessions=180)

    assert out1.exists()
    assert r1["is_synthetic"] is True
    assert r1["is_simulated"] is True
    assert set(r1["variants"].keys()) == {"A", "B", "C", "D"}
    assert r1["primary_comparison"]["predeclared"] is True
    assert r1["rebuttal_comparison"]["predeclared"] is False
    assert r1["primary_comparison"]["mean_diff"] == r2["primary_comparison"]["mean_diff"]
    assert r1["primary_comparison"]["ci_low"] == r2["primary_comparison"]["ci_low"]
    assert r1["primary_comparison"]["ci_high"] == r2["primary_comparison"]["ci_high"]
    assert r1["manifest"]["dataset_sha256"] == r2["manifest"]["dataset_sha256"]
    assert "random_filter_baseline" in r1
    assert "equal_weight_buy_and_hold" in r1
    assert "doubled_friction_d" in r1
