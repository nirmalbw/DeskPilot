"""DeskPilot command-line entry point (`demo`, `experiment`, `study`, `serve`, `worker`,
`integrations`, `paper`, `autopilot`)."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from deskpilot.contracts import (
    SECTION3_FIXTURE,
    ZERO,
    AgentVerdict,
    ApprovalExpiredError,
    DeskPilotError,
    ProposalSnapshot,
    RiskReviewOutput,
    RiskVetoError,
    Side,
    TradingMode,
    ValidationError,
    Variant,
    format_ist,
    load_env_file,
    utc_now,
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


def _positive_decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = ZERO
    if not value.is_finite() or value <= ZERO:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def _run_paper(args: argparse.Namespace) -> int:
    from deskpilot.execution.megabull import MegaBullClient, MegaBullConfig

    try:
        with MegaBullClient(MegaBullConfig.from_env()) as client:
            if args.action == "price":
                for symbol in args.symbols:
                    q = client.quote(symbol)
                    print(f"{q.name} ({q.exchange}): ₹{q.price} | fetched {format_ist(utc_now())}")
                print("Last traded price; it does not move while the market is closed.")
            elif args.action == "account":
                acct = client.account()
                print(
                    f"Virtual money: ₹{acct['virtualMoney']} | "
                    f"blocked: ₹{acct['virtualMoneyBlocked']} | "
                    f"available: ₹{acct['virtualMoneyLeft']}"
                )
            elif args.action == "orders":
                orders = client.orders()
                for o in orders:
                    print(
                        f"#{o.get('id')} {o.get('type')} {o.get('qty')} "
                        f"{o.get('instrumentName')} {o.get('executionType')} "
                        f"@ ₹{o.get('price')} {o.get('status')}"
                    )
                if not orders:
                    print("No orders today.")
            elif args.action == "positions":
                held = [("position", p) for p in client.positions()]
                held += [("holding", h) for h in client.holdings()]
                for kind, p in held:
                    print(
                        f"{kind}: {p.get('instrumentName')} qty={p.get('qty')} "
                        f"avg=₹{p.get('priceAvg')} P&L=₹{p.get('pl')}"
                    )
                if not held:
                    print("No positions or holdings.")
            elif args.action == "cancel":
                client.cancel_order(args.order_id)
                print(f"Order #{args.order_id} cancelled.")
            else:
                order = client.place_order(
                    symbol=args.symbol,
                    side=Side(args.action.upper()),
                    quantity=args.quantity,
                    limit_price=args.limit,
                    duration="MIS" if args.intraday else "CNC",
                )
                print(
                    f"VIRTUAL order #{order.get('id')}: {args.action.upper()} {args.quantity} "
                    f"{args.symbol.upper()} -> {order.get('status')}"
                )
    except DeskPilotError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def _run_study(args: argparse.Namespace) -> int:
    from deskpilot.study import pipeline

    try:
        if args.action == "fetch":
            q = pipeline.fetch()
            print(
                f"{q['companies_kept']} companies ({q['companies_kept_no_longer_trading']} no "
                f"longer trading), {q['first_date']} to {q['last_date']}. "
                f"{q['second_source']['agree_within_half_a_percent']:.1%} of daily returns agree "
                "with Upstox."
            )
        elif args.action == "freeze":
            p = pipeline.freeze(reason=args.reason)
            print(
                f"Chosen on 2010-2019 data: {p['chosen_model']}. Design {p['design_sha256'][:12]}"
            )
        else:
            pipeline_step = pipeline.run_test if args.action == "test" else pipeline.load_result
            print(pipeline.describe(pipeline_step()))
    except DeskPilotError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def _run_autopilot(args: argparse.Namespace) -> int:
    import logging

    from deskpilot.agents.providers import GroqProvider
    from deskpilot.autopilot import Autopilot
    from deskpilot.execution.megabull import MegaBullClient, MegaBullConfig

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    logging.getLogger("deskpilot.autopilot").setLevel(logging.INFO)
    if not os.getenv("GROQ_API_KEY"):
        print("Error: the AI agents need GROQ_API_KEY in .env.", file=sys.stderr)
        return 1
    engine = make_engine(f"sqlite:///{args.db}")
    init_db(engine)
    try:
        client = MegaBullClient(MegaBullConfig.from_env())
    except DeskPilotError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    provider = GroqProvider(max_tokens=2048, correct_citations=True)
    pilot = Autopilot(client, provider, make_session_factory(engine))
    try:
        if args.once:
            pilot.tick()
            status = pilot.status()
            for decision in status["decisions"][:10]:
                print(
                    f"{decision['at_ist']} {decision['symbol']}: {decision['outcome']} "
                    f"{decision['order_state'] or ''} | {decision['reason']}"
                )
            return 1 if status["last_error"] else 0

        import uvicorn

        from deskpilot.api.app import create_app

        web_dir = Path(__file__).resolve().parents[2] / "web" / "dist"
        app = create_app(autopilot=pilot, web_dir=web_dir)
        print(f"AI autopilot (virtual money only): http://127.0.0.1:{args.port}")
        pilot.start()
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        return 0
    finally:
        pilot.stop()
        client.close()
        engine.dispose()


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

    p_study = sub.add_parser("study", help="Train on 2010-2019 NSE prices, test on 2020 onwards.")
    study = p_study.add_subparsers(dest="action", required=True)
    study.add_parser("fetch", help="Download, clean and cross-check prices (160 MB).")
    p_freeze = study.add_parser("freeze", help="Choose the model on 2010-2019 and lock the design.")
    p_freeze.add_argument("--reason", help="Required, and published, once the test was opened.")
    study.add_parser("test", help="Judge the locked design on 2020 onwards.")
    study.add_parser("show", help="Print the stored result; needs no data.")

    p_serve = sub.add_parser("serve", help="Start the FastAPI research server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    p_worker = sub.add_parser("worker", help="Process pending outbox order intents once.")
    p_worker.add_argument("--db", default="deskpilot_demo.db")

    sub.add_parser("integrations", help="Show integration settings status (offline).")

    p_auto = sub.add_parser(
        "autopilot", help="Let the AI agents trade MegaBull virtual money, with the web UI."
    )
    p_auto.add_argument("--db", default="deskpilot_live.db")
    p_auto.add_argument("--port", type=int, default=8000)
    p_auto.add_argument("--once", action="store_true", help="Run one cycle and exit.")

    p_paper = sub.add_parser("paper", help="MegaBull live prices and virtual-money orders.")
    paper = p_paper.add_subparsers(dest="action", required=True)
    paper.add_parser("price", help="Show live prices.").add_argument("symbols", nargs="+")
    paper.add_parser("account", help="Show the virtual balance.")
    paper.add_parser("orders", help="Show today's orders.")
    paper.add_parser("positions", help="Show positions and holdings.")
    paper.add_parser("cancel", help="Cancel a pending order.").add_argument("order_id", type=int)
    for action in ("buy", "sell"):
        p_order = paper.add_parser(action, help=f"Place a virtual {action} order.")
        p_order.add_argument("symbol")
        p_order.add_argument("quantity", type=int)
        p_order.add_argument("--limit", type=_positive_decimal, help="Limit price; default market.")
        p_order.add_argument("--intraday", action="store_true", help="MIS instead of delivery.")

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
    if args.command == "study":
        return _run_study(args)
    if args.command == "autopilot":
        return _run_autopilot(args)
    if args.command == "paper":
        return _run_paper(args)
    if args.command == "integrations":
        from deskpilot.execution.megabull import MegaBullConfig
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
        megabull = "configured" if MegaBullConfig.from_env().configured else "not configured"
        print(f"MegaBull paper trading: {megabull}")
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
