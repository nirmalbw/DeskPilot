"""FastAPI backend matching docs/api.md (v1.0.0).

Safety boundary:
- `POST /api/proposals/{proposal_id}/reveal` is isolated here and NEVER imported by
  `deskpilot.agents.*` or any LLM tool.
- Real-money execution stays hard-disabled (`LIVE_DISABLED` always blocked).
- Demo mode initializes with deterministic Section 3 synthetic fixture proposals.
"""

from __future__ import annotations

import json
import math
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from deskpilot.contracts import (
    CONTRACT_VERSION,
    SECTION3_FIXTURE,
    ZERO,
    AgentVerdict,
    ApprovalExpiredError,
    DeskPilotError,
    LiveTradingDisabledError,
    ProposalSnapshot,
    RiskVetoError,
    Side,
    SystemHaltedError,
    TradingMode,
    UnauthorizedApprovalError,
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
    OrderEventRow,
    OrderIntentRow,
    ProposalRow,
)
from deskpilot.db.session import init_db, make_engine, make_session_factory
from deskpilot.execution.approval import (
    approve_proposal,
    create_proposal,
    get_available_cash,
    is_halted,
    reject_proposal,
    set_halt,
)
from deskpilot.execution.broker import PaperBroker
from deskpilot.execution.worker import process_outbox_once
from deskpilot.fixtures import (
    SLICE1_CUTOFF_UTC,
    SLICE1_DAILY_BARS,
    slice1_evidence,
    slice1_fixture_reports,
)
from deskpilot.math.fees import DEFAULT_NSE_DELIVERY_FEES
from deskpilot.math.sizing import SizingInput, compute_position_size

if TYPE_CHECKING:
    from deskpilot.autopilot import Autopilot

# Isolated future outcomes map — NEVER exposed to agents or tools!
_ISOLATED_FUTURE_OUTCOMES: dict[str, dict[str, Any]] = {
    "prop_slice1_001": {
        "entry_open": "249.50",
        "exit_open": "254.00",
        "exit_reason": "time_exit_t+6",
        "realized_net_pnl": "180.00",
        "ref_trade_net_ret_5d": 0.0156,
        "is_synthetic": True,
        "note": "SYNTHETIC outcome revealed only on explicit human request.",
    },
    "prop_slice1_veto": {
        "entry_open": "248.00",
        "exit_open": "230.00",
        "exit_reason": "stop_gap",
        "realized_net_pnl": "-760.00",
        "ref_trade_net_ret_5d": -0.0725,
        "is_synthetic": True,
        "note": "SYNTHETIC counterexample where veto avoided a gap loss.",
    },
}


class ApproveRequest(BaseModel):
    approval_token: str
    actor_id: str = "student"
    chat_id: str = "local_sim"
    idempotency_key: str | None = None


class RejectRequest(BaseModel):
    actor_id: str = "student"
    chat_id: str = "local_sim"
    reason: str = "User rejected in terminal"


class HaltRequest(BaseModel):
    halted: bool
    reason: str = "Manual kill switch toggle"


class WorkerRunRequest(BaseModel):
    simulate_crash_after_broker_accept: bool = False


class AutopilotRequest(BaseModel):
    enabled: bool | None = None
    scan_now: bool = False


class StressRequest(BaseModel):
    equity: str = "100000.00"
    cash_available: str = "100000.00"
    risk_fraction: str = "0.005"
    exposure_cap_fraction: str = "0.10"
    price_cap: str = "250.00"
    stop_price: str = "240.00"
    friction_per_share: str = "1.00"
    gap_price: str = "230.00"
    vol_shock_multiplier: float = 1.0


def _seed_demo_data(sf: Any) -> None:
    with sf() as session:
        if session.get(AccountRow, "paper_acct_1") is not None:
            return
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
        ev_ids = [e.evidence_id for e in slice1_evidence()]
        future_exp = utc_now() + timedelta(hours=24)
        p1 = ProposalSnapshot(
            proposal_id="prop_slice1_001",
            snapshot_id="snap_slice1_001",
            account_id="paper_acct_1",
            mode=TradingMode.PAPER,
            variant=Variant.D,
            symbol=str(SECTION3_FIXTURE["symbol"]),
            masked_symbol=str(SECTION3_FIXTURE["masked_symbol"]),
            side=Side.BUY,
            as_of_utc=SLICE1_CUTOFF_UTC,
            expires_at_utc=future_exp,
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
            ai_verdict=AgentVerdict.PASS,
            risk_passed=True,
            disagreement_note="Bear flagged ₹840 gap shock vs ₹500 risk budget.",
            evidence_ids=ev_ids,
            approval_token="tok_slice1_001",
            is_simulated=True,
        )
        p2 = p1.model_copy(
            update={
                "proposal_id": "prop_slice1_veto",
                "snapshot_id": "snap_slice1_002",
                "symbol": "BETA-SYN",
                "masked_symbol": "SYN_002",
                "ai_verdict": AgentVerdict.VETO,
                "risk_passed": False,
                "disagreement_note": "Risk Manager vetoed due to gap-loss excess & high vol.",
                "approval_token": "tok_slice1_veto",
                "expires_at_utc": future_exp,
            }
        )
        create_proposal(session, p1, owner_id="student", chat_id="local_sim")
        create_proposal(session, p2, owner_id="student", chat_id="local_sim")
        session.commit()


def _serialize_proposal(row: ProposalRow) -> dict[str, Any]:
    return {
        "proposal_id": row.proposal_id,
        "snapshot_id": row.snapshot_id,
        "account_id": row.account_id,
        "mode": row.mode,
        "variant": row.variant,
        "symbol": row.symbol,
        "masked_symbol": row.masked_symbol,
        "side": row.side,
        "as_of_utc": row.as_of_utc.isoformat(),
        "as_of_ist": format_ist(row.as_of_utc),
        "expires_at_utc": row.expires_at_utc.isoformat(),
        "expires_at_ist": format_ist(row.expires_at_utc),
        "holding_sessions": row.holding_sessions,
        "exit_policy": row.exit_policy,
        "quantity": row.quantity,
        "price_cap": str(row.price_cap),
        "stop_price": str(row.stop_price),
        "cash_required": str(row.cash_required),
        "estimated_fees": str(row.estimated_fees),
        "planned_loss": str(row.planned_loss),
        "gap_loss": str(row.gap_loss),
        "gap_price": str(row.gap_price),
        "binding_constraint": row.binding_constraint,
        "model_probability": row.model_probability,
        "ai_verdict": row.ai_verdict,
        "risk_passed": row.risk_passed,
        "state": row.state,
        "disagreement_note": row.disagreement_note,
        "evidence_ids": json.loads(row.evidence_ids_json),
        "is_simulated": row.is_simulated,
    }


def _http_status(exc: DeskPilotError) -> int:
    if isinstance(exc, UnauthorizedApprovalError):
        return 403
    if isinstance(exc, LiveTradingDisabledError | RiskVetoError | SystemHaltedError):
        return 409
    if isinstance(exc, ApprovalExpiredError):
        return 410
    return 400


def _live_proposal_detail(row: ProposalRow, autopilot: Autopilot) -> dict[str, Any]:
    """Real evidence and agent reports; rule-based exits have none, so say so plainly."""
    detail = autopilot.proposal_detail(row.proposal_id) or {}
    reports = detail.get("reports") or {}
    is_exit = row.side == Side.SELL.value
    missing = "Rule-based exit; the agents were not consulted." if is_exit else "No valid output."
    for role in ("bull", "bear"):
        reports[role] = reports.get(role) or {
            "role": role,
            "stance": "ABSTAIN",
            "summary": missing,
            "invalidation_condition": "None",
            "citations": [],
        }
    reports["risk_manager"] = reports.get("risk_manager") or {
        "verdict": row.ai_verdict,
        "reason_codes": [],
        "summary": row.disagreement_note or missing,
        "counterargument": "None",
        "citations": [],
    }
    empty_sizing = {
        "risk_budget": "0.00",
        **dict.fromkeys(("q_risk", "q_exposure", "q_cash", "q_liquidity", "q_portfolio"), 0),
        "q_final": row.quantity,
        "binding_constraint": row.binding_constraint,
    }
    return {
        **_serialize_proposal(row),
        "bars_until_cutoff": detail.get("bars_until_cutoff") or [],
        "evidence": detail.get("evidence") or [],
        "reports": reports,
        "future_hidden": False,
        "sizing_breakdown": detail.get("sizing_breakdown") or empty_sizing,
    }


def create_app(
    database_url: str = "sqlite:///./deskpilot_api.db",
    *,
    experiment_artifact: str = "artifacts/experiment_latest.json",
    study_artifact: str = "artifacts/market_study.json",
    seed_demo: bool = True,
    autopilot: Autopilot | None = None,
    web_dir: Path | None = None,
) -> FastAPI:
    """Create a configured DeskPilot FastAPI app instance."""
    load_env_file()
    account_id = "paper_acct_1"
    if autopilot is not None:
        from deskpilot.autopilot import ACCOUNT_ID

        account_id = ACCOUNT_ID
        seed_demo = False
        sf = autopilot.sf
        engine = sf.kw["bind"]
    else:
        engine = make_engine(database_url)
        init_db(engine)
        sf = make_session_factory(engine)
    broker = PaperBroker()
    if seed_demo:
        _seed_demo_data(sf)

    app_inst = FastAPI(
        title="DeskPilot Research API",
        version=CONTRACT_VERSION,
        description="Paper-first multi-agent equity trading research API. Live execution disabled.",
    )
    app_inst.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app_inst.state.sf = sf
    app_inst.state.broker = broker
    app_inst.state.engine = engine

    @app_inst.get("/api/health")
    def health() -> dict[str, Any]:
        with sf() as session:
            halted, reason = is_halted(session)
        return {
            "status": "ok",
            "contract_version": CONTRACT_VERSION,
            "mode": TradingMode.PAPER.value,
            "live_enabled": False,
            "halted": halted,
            "halt_reason": reason,
            "simulated": autopilot is None,
            "autopilot": autopilot is not None,
        }

    @app_inst.get("/api/autopilot")
    def autopilot_status() -> dict[str, Any]:
        if autopilot is None:
            raise HTTPException(status_code=404, detail="Start it with: deskpilot autopilot")
        return autopilot.status()

    @app_inst.post("/api/autopilot")
    def autopilot_control(body: AutopilotRequest) -> dict[str, Any]:
        if autopilot is None:
            raise HTTPException(status_code=404, detail="Start it with: deskpilot autopilot")
        if body.enabled is not None:
            autopilot.enabled = body.enabled
        if body.scan_now:
            autopilot.request_scan()
        return autopilot.status()

    @app_inst.get("/api/proposals")
    def list_proposals() -> list[dict[str, Any]]:
        with sf() as session:
            rows = (
                session.query(ProposalRow)
                .order_by(ProposalRow.created_at_utc.desc(), ProposalRow.proposal_id)
                .all()
            )
            if autopilot is None:
                rows.sort(key=lambda r: r.proposal_id)
            return [_serialize_proposal(r) for r in rows]

    @app_inst.get("/api/proposals/{proposal_id}")
    def get_proposal(proposal_id: str) -> dict[str, Any]:
        with sf() as session:
            row = session.get(ProposalRow, proposal_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Proposal not found.")
            data = _serialize_proposal(row)
        if autopilot is not None:
            return _live_proposal_detail(row, autopilot)
        reports = slice1_fixture_reports()
        evidence = [e.model_dump(mode="json") for e in slice1_evidence()]
        serialized_reports = {k: v.model_dump(mode="json") for k, v in reports.items()}
        if proposal_id == "prop_slice1_veto":
            for ev in evidence:
                ev["masked_symbol"] = row.masked_symbol
            serialized_reports["risk_manager"]["verdict"] = AgentVerdict.VETO.value
            serialized_reports["risk_manager"]["reason_codes"] = [
                "EXTREME_GAP_RISK",
                "ELEVATED_VOL",
            ]
            serialized_reports["risk_manager"]["summary"] = (
                "[SIMULATED FIXTURE] VETO — gap-down loss exceeds risk budget and volatility "
                "breaches limit."
            )
        fee_sizing = compute_position_size(
            SizingInput(
                equity=Decimal(str(SECTION3_FIXTURE["equity"])),
                cash_available=Decimal(str(SECTION3_FIXTURE["cash"])),
                risk_fraction=Decimal(str(SECTION3_FIXTURE["risk_fraction"])),
                price_cap=row.price_cap,
                stop_price=row.stop_price,
                round_trip_friction_per_share=Decimal(str(SECTION3_FIXTURE["friction_per_share"])),
                exposure_cap_fraction=Decimal(str(SECTION3_FIXTURE["exposure_cap_fraction"])),
                gap_shock_price=row.gap_price,
                fee_schedule=DEFAULT_NSE_DELIVERY_FEES,
            )
        )
        data["bars_until_cutoff"] = SLICE1_DAILY_BARS
        data["evidence"] = evidence
        data["reports"] = serialized_reports
        data["future_hidden"] = True
        data["sizing_breakdown"] = {
            "risk_budget": str(fee_sizing.risk_budget),
            "q_risk": fee_sizing.q_risk,
            "q_exposure": fee_sizing.q_exposure,
            "q_cash": fee_sizing.q_cash,
            "q_liquidity": fee_sizing.q_liquidity,
            "q_portfolio": fee_sizing.q_portfolio,
            "q_final": row.quantity,
            "binding_constraint": row.binding_constraint,
        }
        return data

    @app_inst.post("/api/proposals/{proposal_id}/reveal")
    def reveal_outcome(proposal_id: str) -> dict[str, Any]:
        """ISOLATED outcome reveal endpoint — never exposed to any agent tool."""
        outcome = _ISOLATED_FUTURE_OUTCOMES.get(proposal_id)
        if outcome is None:
            raise HTTPException(status_code=404, detail="No synthetic outcome stored for proposal.")
        return {
            "proposal_id": proposal_id,
            "revealed_at_utc": utc_now().isoformat(),
            **outcome,
        }

    @app_inst.post("/api/proposals/{proposal_id}/approve")
    def approve(proposal_id: str, body: ApproveRequest) -> dict[str, Any]:
        try:
            with sf() as session:
                res = approve_proposal(
                    session,
                    proposal_id=proposal_id,
                    approval_token=body.approval_token,
                    actor_id=body.actor_id,
                    chat_id=body.chat_id,
                    account_id=account_id,
                    mode=TradingMode.PAPER,
                    idempotency_key=body.idempotency_key,
                )
                session.commit()
                return res.model_dump(mode="json")
        except DeskPilotError as exc:
            raise HTTPException(status_code=_http_status(exc), detail=str(exc)) from exc

    @app_inst.post("/api/proposals/{proposal_id}/reject")
    def reject(proposal_id: str, body: RejectRequest) -> dict[str, Any]:
        try:
            with sf() as session:
                row = reject_proposal(
                    session,
                    proposal_id=proposal_id,
                    actor_id=body.actor_id,
                    chat_id=body.chat_id,
                    reason=body.reason,
                )
                session.commit()
                return {"proposal_id": row.proposal_id, "state": row.state}
        except DeskPilotError as exc:
            raise HTTPException(status_code=_http_status(exc), detail=str(exc)) from exc

    @app_inst.get("/api/orders")
    def orders() -> dict[str, Any]:
        with sf() as session:
            acct = session.get(AccountRow, account_id)
            avail = get_available_cash(session, account_id) if acct else ZERO
            reservations = session.query(CashReservationRow).all()
            intents = session.query(OrderIntentRow).order_by(OrderIntentRow.created_at_utc).all()
            events = session.query(OrderEventRow).order_by(OrderEventRow.event_id).all()
            fills = session.query(FillRow).all()
            ledger = session.query(LedgerEntryRow).order_by(LedgerEntryRow.entry_id).all()
            return {
                "account": {
                    "account_id": acct.account_id if acct else account_id,
                    "mode": acct.mode if acct else TradingMode.PAPER.value,
                    "cash": str(acct.cash) if acct else "0.00",
                    "available_cash": str(avail),
                    "equity": str(acct.equity) if acct else "0.00",
                },
                "reservations": [
                    {
                        "reservation_id": r.reservation_id,
                        "proposal_id": r.proposal_id,
                        "amount": str(r.amount),
                        "status": r.status,
                    }
                    for r in reservations
                ],
                "orders": [
                    {
                        "order_intent_id": o.order_intent_id,
                        "proposal_id": o.proposal_id,
                        "client_order_id": o.client_order_id,
                        "broker_order_id": o.broker_order_id,
                        "symbol": o.symbol,
                        "side": o.side,
                        "quantity": o.quantity,
                        "filled_qty": o.filled_qty,
                        "price_cap": str(o.price_cap),
                        "avg_fill_price": str(o.avg_fill_price) if o.avg_fill_price else None,
                        "state": o.state,
                        "error_message": o.error_message,
                    }
                    for o in intents
                ],
                "events": [
                    {
                        "event_id": e.event_id,
                        "order_intent_id": e.order_intent_id,
                        "from_state": e.from_state,
                        "to_state": e.to_state,
                        "detail": e.detail,
                        "created_at_utc": e.created_at_utc.isoformat(),
                    }
                    for e in events
                ],
                "fills": [
                    {
                        "fill_id": f.fill_id,
                        "broker_fill_id": f.broker_fill_id,
                        "order_intent_id": f.order_intent_id,
                        "quantity": f.quantity,
                        "fill_price": str(f.fill_price),
                        "fees": str(f.fees),
                    }
                    for f in fills
                ],
                "ledger": [
                    {
                        "entry_id": le.entry_id,
                        "entry_type": le.entry_type,
                        "cash_delta": str(le.cash_delta),
                        "reserved_delta": str(le.reserved_delta),
                        "shares_delta": le.shares_delta,
                        "symbol": le.symbol,
                        "ref_id": le.ref_id,
                        "note": le.note,
                    }
                    for le in ledger
                ],
            }

    @app_inst.post("/api/worker/run")
    def run_worker(body: WorkerRunRequest | None = None) -> dict[str, Any]:
        if autopilot is not None:
            raise HTTPException(status_code=409, detail="The autopilot processes its own orders.")
        crash = bool(body and body.simulate_crash_after_broker_accept)
        try:
            processed = process_outbox_once(
                sf,
                broker,
                market_price_fn=lambda _s: Decimal("249.50"),
                simulate_crash_after_broker_accept=crash,
            )
            return {
                "processed_intents": processed,
                "crash_simulated": False,
                "broker_order_count": len(broker.orders),
            }
        except RuntimeError as exc:
            if crash and "Simulated crash after broker acceptance" in str(exc):
                return {
                    "processed_intents": [],
                    "crash_simulated": True,
                    "detail": str(exc),
                    "broker_order_count": len(broker.orders),
                }
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app_inst.post("/api/halt")
    def toggle_halt(body: HaltRequest) -> dict[str, Any]:
        with sf() as session:
            st = set_halt(session, body.halted, body.reason)
            session.commit()
            return {"halted": st.halted, "halt_reason": st.halt_reason, "live_enabled": False}

    @app_inst.post("/api/stress")
    def stress(body: StressRequest) -> dict[str, Any]:
        try:
            if not math.isfinite(body.vol_shock_multiplier):
                raise ValidationError("vol_shock_multiplier must be finite.")
            parsed: dict[str, Decimal] = {}
            for fname in (
                "equity",
                "cash_available",
                "risk_fraction",
                "exposure_cap_fraction",
                "price_cap",
                "stop_price",
                "friction_per_share",
                "gap_price",
            ):
                val = Decimal(getattr(body, fname))
                if not val.is_finite() or abs(val) > Decimal("1e12"):
                    raise ValidationError(f"{fname} must be a finite bounded Decimal.")
                parsed[fname] = val
            price_cap = parsed["price_cap"]
            base_stop = parsed["stop_price"]
            mult = Decimal(str(max(0.5, min(5.0, body.vol_shock_multiplier))))
            shocked_stop = max(Decimal("0.05"), price_cap - (price_cap - base_stop) * mult)
            res = compute_position_size(
                SizingInput(
                    equity=parsed["equity"],
                    cash_available=parsed["cash_available"],
                    risk_fraction=parsed["risk_fraction"],
                    price_cap=price_cap,
                    stop_price=shocked_stop,
                    round_trip_friction_per_share=parsed["friction_per_share"],
                    exposure_cap_fraction=parsed["exposure_cap_fraction"],
                    gap_shock_price=parsed["gap_price"],
                )
            )
            return {
                "hypothetical_only": True,
                "note": "Stateless stress preview — never modifies any approved proposal.",
                "shocked_stop_price": str(shocked_stop),
                **res.model_dump(mode="json"),
            }
        except (ValidationError, ArithmeticError, InvalidOperation) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app_inst.get("/api/experiment")
    def experiment() -> dict[str, Any]:
        path = Path(experiment_artifact)
        if not path.exists():
            raise HTTPException(
                status_code=404,
                detail="Experiment artifact not found. Run `deskpilot experiment` first.",
            )
        return dict(json.loads(path.read_text(encoding="utf-8")))

    @app_inst.get("/api/study")
    def study() -> dict[str, Any]:
        path = Path(study_artifact)
        if not path.exists():
            raise HTTPException(
                status_code=404,
                detail="Study result not found. Run `deskpilot study test` first.",
            )
        return dict(json.loads(path.read_text(encoding="utf-8")))

    if web_dir is not None and (web_dir / "index.html").is_file():
        app_inst.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    return app_inst


def get_app() -> FastAPI:
    """Lazy ASGI factory so importing deskpilot.api.app creates no DB side effects."""
    return create_app()
