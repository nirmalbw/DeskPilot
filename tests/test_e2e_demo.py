"""End-to-end offline acceptance test for the Section 3 vertical slice."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from deskpilot.cli import run_demo


def test_section3_offline_demo_end_to_end(tmp_path: Path) -> None:
    db_file = tmp_path / "demo.db"
    summary = run_demo(str(db_file), as_json=False)

    assert summary["simulated"] is True
    assert summary["mode"] == "PAPER"

    sizing = summary["sizing"]
    assert isinstance(sizing, dict)
    assert Decimal(sizing["risk_budget_inr"]) == Decimal("500.00")
    assert sizing["q_risk"] == 45
    assert sizing["q_exposure"] == 40
    assert sizing["q_final"] == 40
    assert sizing["binding_constraint"] == "exposure"
    assert Decimal(sizing["max_purchase_value_inr"]) == Decimal("10000.00")
    assert Decimal(sizing["planned_loss_inr"]) == Decimal("440.00")
    assert Decimal(sizing["gap_loss_inr"]) == Decimal("840.00")

    approval = summary["approval"]
    assert isinstance(approval, dict)
    assert approval["first_duplicate"] is False
    assert approval["second_duplicate"] is True
    assert approval["first_order_intent_id"] == approval["second_order_intent_id"]

    recovery = summary["recovery"]
    assert isinstance(recovery, dict)
    assert recovery["crash_simulated"] is True
    assert recovery["broker_order_count"] == 1

    safeguards = summary["safeguards"]
    assert isinstance(safeguards, dict)
    assert safeguards["expired_blocked"] is True
    assert safeguards["veto_blocked"] is True
    assert safeguards["missing_price_blocked"] is True

    ledger = summary["ledger"]
    assert isinstance(ledger, dict)
    assert ledger["reservation_count"] == 1
    assert ledger["order_count"] == 1
    assert ledger["fill_count"] == 1
    assert ledger["fill_qty"] == 40
    assert Decimal(ledger["ending_cash_inr"]) == Decimal("100000.00") - Decimal("40") * Decimal(
        ledger["fill_price_inr"]
    )
