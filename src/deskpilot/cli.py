"""DeskPilot command-line entry point (`demo`, `experiment`, `serve`, `worker`, `integrations`)."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

from deskpilot.contracts import (
    SECTION3_FIXTURE,
    ZERO,
    AgentVerdict,
    ApprovalExpiredError,
    ProposalSnapshot,
    RiskReviewOutput,
    RiskVetoError,
    Side,
    TradingMode,
    ValidationError,
    Variant,
    format_ist,
    load_env_file,
)
from deskpilot.db.models import (
    AccountRow,
    CashReservationRow,
    FillRow,
    LedgerEntryRow,
    OrderIntentRow,
)
from deskpilot.db.session import init_db, make_engine, make_session_factory
from deskpilot.execution.approval import approve_proposal, create_proposal
from deskpilot.execution.broker import PaperBroker
from deskpilot.execution.worker import process_outbox_once
from deskpilot.fixtures import (
    SLICE1_CUTOFF_UTC,
    SLICE1_EXPIRY_UTC,
    slice1_evidence,
    slice1_fixture_reports,
)
from deskpilot.math.sizing import SizingInput, compute_position_size


def run_demo(db_path: str = "deskpilot_demo.db", *, as_json: bool = False) -> dict[str, object]:
    """Run the offline Section 3 synthetic vertical slice end-to-end."""
    target = Path(db_path)
    if target.exists():
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_path}{suffix}")
            if p.exists():
                p.unlink()

    engine = make_engine(f"sqlite:///{db_path}")
    init_db(engine)
    sf = make_session_factory(engine)
    broker = PaperBroker()

    # 1. Exact Section 3 sizing calculation (single source of truth in math/sizing.py).
    sizing = compute_position_size(
        SizingInput(
            equity=Decimal(str(SECTION3_FIXTURE["equity"])),
            cash_available=Decimal(str(SECTION3_FIXTURE["cash"])),
            risk_fraction=Decimal(str(SECTION3_FIXTURE["risk_fraction"])),
            price_cap=Decimal(str(SECTION3_FIXTURE["price_cap"])),
            stop_price=Decimal(str(SECTION3_FIXTURE["stop_price"])),
            round_trip_friction_per_share=Decimal(str(SECTION3_FIXTURE["friction_per_share"])),
            exposure_cap_fraction=Decimal(str(SECTION3_FIXTURE["exposure_cap_fraction"])),
            gap_shock_price=Decimal(str(SECTION3_FIXTURE["gap_price"])),
        )
    )
    reports = slice1_fixture_reports()
    risk_review = reports["risk_manager"]
    assert isinstance(risk_review, RiskReviewOutput)
    evidence = slice1_evidence()

    with sf() as session:
        session.add(
            AccountRow(
                account_id="paper_acct_1",
                mode=TradingMode.PAPER.value,
                cash=Decimal("100000.00"),
                equity=Decimal("100000.00"),
                daily_loss_pct=ZERO,
                drawdown_pct=ZERO,
            )
        )
        session.commit()

    # 2. Primary proposal (40 shares, ₹440 planned loss, ₹840 gap loss).
    prop = ProposalSnapshot(
        proposal_id="prop_slice1_001",
        snapshot_id="snap_slice1_001",
        account_id="paper_acct_1",
        mode=TradingMode.PAPER,
        variant=Variant.D,
        symbol=str(SECTION3_FIXTURE["symbol"]),
        masked_symbol=str(SECTION3_FIXTURE["masked_symbol"]),
        side=Side.BUY,
        as_of_utc=SLICE1_CUTOFF_UTC,
        expires_at_utc=SLICE1_EXPIRY_UTC,
        quantity=sizing.q_final,
        price_cap=sizing.price_cap,
        stop_price=sizing.stop_price,
        cash_required=sizing.total_cash_required,
        estimated_fees=sizing.estimated_entry_fees,
        planned_loss=sizing.planned_loss_at_stop,
        gap_loss=sizing.gap_loss_at_shock,
        gap_price=sizing.gap_exit_price,
        binding_constraint=sizing.binding_constraint,
        model_probability=0.62,
        ai_verdict=risk_review.verdict,
        risk_passed=len(sizing.veto_reasons) == 0 and sizing.q_final > 0,
        disagreement_note="Bear highlighted ₹840 gap shock vs ₹500 risk budget.",
        evidence_ids=[e.evidence_id for e in evidence],
        approval_token="tok_slice1_001",
        is_simulated=True,
    )

    with sf() as session:
        create_proposal(session, prop, owner_id="student", chat_id="local_sim")
        session.commit()

    # 3. Approve once, then submit duplicate approval.
    now = SLICE1_CUTOFF_UTC
    with sf() as session:
        first = approve_proposal(
            session,
            proposal_id=prop.proposal_id,
            approval_token=prop.approval_token,
            actor_id="student",
            chat_id="local_sim",
            account_id="paper_acct_1",
            mode=TradingMode.PAPER,
            now_utc=now,
            idempotency_key="idem_1",
        )
        session.commit()

    with sf() as session:
        second = approve_proposal(
            session,
            proposal_id=prop.proposal_id,
            approval_token=prop.approval_token,
            actor_id="student",
            chat_id="local_sim",
            account_id="paper_acct_1",
            mode=TradingMode.PAPER,
            now_utc=now,
            idempotency_key="idem_2",
        )
        session.commit()

    # 4. Simulated worker crash after broker acceptance, followed by recovery reconciliation.
    crash_caught = False
    try:
        process_outbox_once(
            sf,
            broker,
            now_utc=now,
            market_price_fn=lambda _sym: Decimal("249.50"),
            simulate_crash_after_broker_accept=True,
        )
    except RuntimeError:
        crash_caught = True

    recovered_ids = process_outbox_once(
        sf,
        broker,
        now_utc=now,
        market_price_fn=lambda _sym: Decimal("249.50"),
    )

    # 5. Exercise negative safeguards: expired approval, risk veto, missing price.
    expired_prop = prop.model_copy(
        update={
            "proposal_id": "prop_slice1_expired",
            "approval_token": "tok_slice1_expired",
            "expires_at_utc": SLICE1_CUTOFF_UTC,
        }
    )
    vetoed_prop = prop.model_copy(
        update={
            "proposal_id": "prop_slice1_veto",
            "approval_token": "tok_slice1_veto",
            "ai_verdict": AgentVerdict.VETO,
            "risk_passed": False,
        }
    )
    with sf() as session:
        create_proposal(session, expired_prop, owner_id="student", chat_id="local_sim")
        create_proposal(session, vetoed_prop, owner_id="student", chat_id="local_sim")
        session.commit()

    expired_blocked = False
    with sf() as session:
        try:
            approve_proposal(
                session,
                proposal_id=expired_prop.proposal_id,
                approval_token=expired_prop.approval_token,
                actor_id="student",
                chat_id="local_sim",
                account_id="paper_acct_1",
                mode=TradingMode.PAPER,
                now_utc=SLICE1_EXPIRY_UTC,
            )
        except ApprovalExpiredError:
            expired_blocked = True
        session.commit()

    veto_blocked = False
    with sf() as session:
        try:
            approve_proposal(
                session,
                proposal_id=vetoed_prop.proposal_id,
                approval_token=vetoed_prop.approval_token,
                actor_id="student",
                chat_id="local_sim",
                account_id="paper_acct_1",
                mode=TradingMode.PAPER,
                now_utc=now,
            )
        except RiskVetoError:
            veto_blocked = True
        session.commit()

    missing_price_blocked = False
    try:
        compute_position_size(
            SizingInput(
                equity=Decimal("100000.00"),
                cash_available=Decimal("100000.00"),
                risk_fraction=Decimal("0.005"),
                price_cap=Decimal("0"),
                stop_price=Decimal("240.00"),
                round_trip_friction_per_share=Decimal("1.00"),
                exposure_cap_fraction=Decimal("0.10"),
            )
        )
    except ValidationError:
        missing_price_blocked = True

    with sf() as session:
        acct = session.get(AccountRow, "paper_acct_1")
        assert acct is not None
        reservations = session.query(CashReservationRow).all()
        orders = session.query(OrderIntentRow).all()
        fills = session.query(FillRow).all()
        ledger = session.query(LedgerEntryRow).all()
        summary: dict[str, object] = {
            "simulated": True,
            "mode": TradingMode.PAPER.value,
            "as_of_ist": format_ist(SLICE1_CUTOFF_UTC),
            "symbol": prop.symbol,
            "sizing": {
                "risk_budget_inr": str(sizing.risk_budget),
                "q_risk": sizing.q_risk,
                "q_exposure": sizing.q_exposure,
                "q_final": sizing.q_final,
                "binding_constraint": sizing.binding_constraint,
                "max_purchase_value_inr": str(sizing.max_purchase_value),
                "planned_loss_inr": str(sizing.planned_loss_at_stop),
                "gap_price_inr": str(sizing.gap_exit_price),
                "gap_loss_inr": str(sizing.gap_loss_at_shock),
            },
            "approval": {
                "first_order_intent_id": first.order_intent_id,
                "first_duplicate": first.duplicate,
                "second_order_intent_id": second.order_intent_id,
                "second_duplicate": second.duplicate,
            },
            "recovery": {
                "crash_simulated": crash_caught,
                "recovered_intents": recovered_ids,
                "broker_order_count": len(broker.orders),
            },
            "safeguards": {
                "expired_blocked": expired_blocked,
                "veto_blocked": veto_blocked,
                "missing_price_blocked": missing_price_blocked,
            },
            "ledger": {
                "reservation_count": len(reservations),
                "order_count": len(orders),
                "fill_count": len(fills),
                "ledger_entry_count": len(ledger),
                "ending_cash_inr": str(acct.cash),
                "fill_price_inr": str(fills[0].fill_price) if fills else None,
                "fill_qty": fills[0].quantity if fills else 0,
            },
        }

    engine.dispose()

    if as_json:
        print(json.dumps(summary, indent=2))
    else:
        print("=== DeskPilot Offline Paper Demo [SIMULATED FIXTURES — NO REAL MONEY] ===")
        print(f"As of: {summary['as_of_ist']} | Mode: PAPER | Symbol: {prop.symbol}")
        print(
            f"Sizing: risk_budget=₹{sizing.risk_budget}, q_risk={sizing.q_risk}, "
            f"q_exposure={sizing.q_exposure}, q_final={sizing.q_final} "
            f"(binding: {sizing.binding_constraint})"
        )
        print(
            f"Max buy: ₹{sizing.max_purchase_value} | Planned loss: ₹{sizing.planned_loss_at_stop} "
            f"| Gap exit @ ₹{sizing.gap_exit_price}: ₹{sizing.gap_loss_at_shock}"
        )
        print(
            f"Duplicate approval: first_dup={first.duplicate}, second_dup={second.duplicate}, "
            f"same_order={first.order_intent_id == second.order_intent_id}"
        )
        print(
            f"Crash recovery: crash_caught={crash_caught}, "
            f"broker_orders={len(broker.orders)}, fills={len(fills)}"
        )
        print(
            f"Safeguards: expired_blocked={expired_blocked}, "
            f"veto_blocked={veto_blocked}, missing_price_blocked={missing_price_blocked}"
        )
        print(f"Ending cash: ₹{acct.cash} | Ledger rows: {len(ledger)}")
    return summary


def main(argv: list[str] | None = None) -> int:
    # Redirected Windows output defaults to a legacy code page that cannot print the rupee sign.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    load_env_file()
    parser = argparse.ArgumentParser(prog="deskpilot")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the offline Section 3 synthetic paper demo.")
    p_demo.add_argument("--db", default="deskpilot_demo.db")
    p_demo.add_argument("--json", action="store_true")

    env_provider = os.getenv("DESKPILOT_LLM_PROVIDER", "fixture")
    default_provider = (
        env_provider if env_provider in ("fixture", "recorded", "ollama", "groq") else "fixture"
    )
    p_exp = sub.add_parser("experiment", help="Run the frozen A/B/C/D experiment harness.")
    p_exp.add_argument("--seed", type=int, default=42)
    p_exp.add_argument("--out", default="artifacts/experiment_latest.json")
    p_exp.add_argument(
        "--provider",
        default=default_provider,
        choices=["fixture", "recorded", "ollama", "groq"],
    )
    p_exp.add_argument("--model", default=None, help="Optional model override (e.g. Groq/Ollama).")
    p_exp.add_argument("--window-days", type=int, default=40)

    p_serve = sub.add_parser("serve", help="Start the FastAPI research server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    p_worker = sub.add_parser("worker", help="Process pending outbox order intents once.")
    p_worker.add_argument("--db", default="deskpilot_demo.db")

    sub.add_parser("integrations", help="Show Telegram/Upstox settings status (offline).")

    args = parser.parse_args(argv)
    if args.command == "demo":
        run_demo(args.db, as_json=args.json)
        return 0
    if args.command == "experiment":
        from deskpilot.experiment.runner import run_experiment

        result = run_experiment(
            seed=args.seed,
            out_path=args.out,
            provider_name=args.provider,
            model=args.model,
            window_days=args.window_days,
        )
        print(
            f"Experiment complete ({result['provider_label']}): "
            f"primary D-B mean daily net return = {result['primary_comparison']['mean_diff']:.6f}, "
            f"95% CI [{result['primary_comparison']['ci_low']:.6f}, "
            f"{result['primary_comparison']['ci_high']:.6f}] -> {args.out}"
        )
        return 0
    if args.command == "serve":
        import uvicorn

        uvicorn.run(
            "deskpilot.api.app:get_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=False,
        )
        return 0
    if args.command == "integrations":
        from deskpilot.execution.telegram import TelegramConfig
        from deskpilot.execution.upstox_sandbox import UpstoxSandboxConfig

        try:
            telegram = TelegramConfig.from_env()
        except ValidationError as exc:
            print(f"Telegram: invalid settings: {exc}", file=sys.stderr)
            return 1
        upstox = UpstoxSandboxConfig.from_env()
        secret_set = telegram is not None and bool(telegram.webhook_secret)
        print(f"Telegram: {'configured' if telegram else 'not configured'}")
        print(f"Telegram webhook secret: {'set' if secret_set else 'not set'}")
        print(f"Upstox sandbox: {'configured' if upstox.configured else 'not configured'}")
        print("Settings only; no connection was attempted.")
        return 0
    if args.command == "worker":
        engine = make_engine(f"sqlite:///{args.db}")
        init_db(engine)
        sf = make_session_factory(engine)
        broker = PaperBroker()
        broker_state = Path(f"{args.db}.broker.json")
        if broker_state.exists():
            broker.load_state(broker_state)
        else:
            print(
                f"WARNING: No persisted broker state found at {broker_state}; "
                "cannot reconcile pre-restart in-flight orders.",
                file=sys.stderr,
            )
        processed = process_outbox_once(sf, broker)
        broker.save_state(broker_state)
        print(f"Processed {len(processed)} outbox intent(s): {processed}")
        engine.dispose()
        return 0
    print(f"Unknown command: {args.command}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
