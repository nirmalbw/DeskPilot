"""Concurrency, recovery, safeguard, and migration tests for the execution layer."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from deskpilot.contracts import (
    ZERO,
    AgentVerdict,
    ApprovalExpiredError,
    LiveTradingDisabledError,
    OrderState,
    ProposalSnapshot,
    RiskVetoError,
    Side,
    SystemHaltedError,
    TradingMode,
    UnauthorizedApprovalError,
    ValidationError,
    Variant,
)
from deskpilot.db.models import (
    AccountRow,
    ApprovalRow,
    Base,
    CashReservationRow,
    FillRow,
    LedgerEntryRow,
    OrderIntentRow,
    OutboxEventRow,
    PositionRow,
    ProposalRow,
)
from deskpilot.db.session import init_db, make_engine, make_session_factory
from deskpilot.execution.approval import (
    ApprovalResult,
    approve_proposal,
    create_proposal,
    get_available_cash,
    reject_proposal,
    set_halt,
)
from deskpilot.execution.broker import BrokerOrderRequest, BrokerOrderResponse, PaperBroker
from deskpilot.execution.worker import process_outbox_once

BASE_UTC = datetime(2026, 12, 27, 9, 30, tzinfo=UTC)


def _setup_db(
    tmp_path: Path, name: str = "test.db", cash: Decimal = Decimal("100000.00")
) -> tuple[sessionmaker[Session], Engine]:
    db_file = tmp_path / name
    engine = make_engine(f"sqlite:///{db_file}")
    init_db(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        session.add(
            AccountRow(
                account_id="acct_1",
                mode=TradingMode.PAPER.value,
                cash=cash,
                equity=cash,
                daily_loss_pct=Decimal("0.0125"),
                drawdown_pct=Decimal("0.0250"),
                updated_at_utc=BASE_UTC,
            )
        )
        session.commit()
    return sf, engine


def _make_proposal(
    proposal_id: str = "prop_1",
    *,
    token: str | None = None,
    quantity: int = 40,
    price_cap: Decimal = Decimal("250.00"),
    cash_required: Decimal | None = None,
    estimated_fees: Decimal = ZERO,
    expires_at_utc: datetime | None = None,
    mode: TradingMode = TradingMode.PAPER,
    ai_verdict: AgentVerdict = AgentVerdict.PASS,
    risk_passed: bool = True,
) -> ProposalSnapshot:
    req_cash = cash_required if cash_required is not None else price_cap * Decimal(quantity)
    return ProposalSnapshot(
        proposal_id=proposal_id,
        snapshot_id=f"snap_{proposal_id}",
        account_id="acct_1",
        mode=mode,
        variant=Variant.D,
        symbol="ACME-SYN",
        masked_symbol="SYN_001",
        side=Side.BUY,
        as_of_utc=BASE_UTC,
        expires_at_utc=expires_at_utc or (BASE_UTC + timedelta(minutes=30)),
        quantity=quantity,
        price_cap=price_cap,
        stop_price=Decimal("240.00"),
        cash_required=req_cash,
        estimated_fees=estimated_fees,
        planned_loss=Decimal("440.00"),
        gap_loss=Decimal("840.00"),
        gap_price=Decimal("230.00"),
        binding_constraint="exposure",
        model_probability=0.62,
        ai_verdict=ai_verdict,
        risk_passed=risk_passed,
        approval_token=token or f"tok_{proposal_id}",
        is_simulated=True,
    )


def _assert_ledger_conserved(
    session: Session, account_id: str, starting_cash: Decimal, symbol: str = "ACME-SYN"
) -> None:
    acct = session.get(AccountRow, account_id)
    assert acct is not None
    entries = session.scalars(
        select(LedgerEntryRow).where(LedgerEntryRow.account_id == account_id)
    ).all()
    cash_sum = sum((e.cash_delta for e in entries), ZERO)
    res_sum = sum((e.reserved_delta for e in entries), ZERO)
    shares_sum = sum(e.shares_delta for e in entries if e.symbol == symbol)
    active_res = sum(
        session.scalars(
            select(CashReservationRow.amount).where(
                CashReservationRow.account_id == account_id,
                CashReservationRow.status == "ACTIVE",
            )
        ).all(),
        ZERO,
    )
    pos = session.scalars(
        select(PositionRow).where(
            PositionRow.account_id == account_id,
            PositionRow.symbol == symbol,
        )
    ).one_or_none()
    assert acct.cash == starting_cash + cash_sum
    assert res_sum == active_res
    assert shares_sum == (0 if pos is None else pos.quantity)


def test_decimal_and_utc_roundtrip(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    try:
        with sf() as session:
            acct = session.get(AccountRow, "acct_1")
            assert acct is not None
            assert acct.cash == Decimal("100000.00")
            assert str(acct.cash) == "100000.00"
            assert acct.daily_loss_pct == Decimal("0.0125")
            assert acct.updated_at_utc.tzinfo == UTC
            assert acct.updated_at_utc == BASE_UTC
    finally:
        engine.dispose()


def test_two_simultaneous_approvals_create_single_order(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker()
    try:
        prop = _make_proposal("prop_race")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            session.commit()

        barrier = threading.Barrier(2)
        results: list[ApprovalResult] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def _worker(idem: str) -> None:
            try:
                with sf() as session:
                    barrier.wait()
                    res = approve_proposal(
                        session,
                        proposal_id=prop.proposal_id,
                        approval_token=prop.approval_token,
                        actor_id="u1",
                        chat_id="c1",
                        account_id="acct_1",
                        mode=TradingMode.PAPER,
                        now_utc=BASE_UTC,
                        idempotency_key=idem,
                    )
                    session.commit()
                    with lock:
                        results.append(res)
            except Exception as exc:
                with lock:
                    errors.append(exc)

        t1 = threading.Thread(target=_worker, args=("k1",))
        t2 = threading.Thread(target=_worker, args=("k2",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert errors == []
        assert len(results) == 2
        assert sorted(r.duplicate for r in results) == [False, True]
        assert results[0].order_intent_id == results[1].order_intent_id

        process_outbox_once(sf, broker, now_utc=BASE_UTC)
        assert len(broker.orders) == 1

        with sf() as session:
            assert len(session.scalars(select(CashReservationRow)).all()) == 1
            assert len(session.scalars(select(OrderIntentRow)).all()) == 1
            assert len(session.scalars(select(ApprovalRow)).all()) == 1
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_expired_approval_marks_expired_with_zero_side_effects(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    try:
        prop = _make_proposal("prop_exp", expires_at_utc=BASE_UTC + timedelta(minutes=5))
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            session.commit()

        with sf() as session:
            with pytest.raises(ApprovalExpiredError):
                approve_proposal(
                    session,
                    proposal_id=prop.proposal_id,
                    approval_token=prop.approval_token,
                    actor_id="u1",
                    chat_id="c1",
                    account_id="acct_1",
                    mode=TradingMode.PAPER,
                    now_utc=BASE_UTC + timedelta(minutes=5),
                )
            session.commit()

        with sf() as session:
            row = session.get(ProposalRow, "prop_exp")
            assert row is not None and row.state == OrderState.EXPIRED.value
            assert session.scalars(select(CashReservationRow)).all() == []
            assert session.scalars(select(OrderIntentRow)).all() == []
            assert session.scalars(select(OutboxEventRow)).all() == []
    finally:
        engine.dispose()


def test_competing_cash_blocks_second_proposal(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path, cash=Decimal("15000.00"))
    try:
        p1 = _make_proposal("p1", quantity=40, cash_required=Decimal("10000.00"))
        p2 = _make_proposal("p2", quantity=24, cash_required=Decimal("6000.00"))
        with sf() as session:
            create_proposal(session, p1, owner_id="u1", chat_id="c1")
            create_proposal(session, p2, owner_id="u1", chat_id="c1")
            session.commit()

        with sf() as session:
            approve_proposal(
                session,
                proposal_id="p1",
                approval_token=p1.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()
            assert get_available_cash(session, "acct_1") == Decimal("5000.00")

        with sf() as session, pytest.raises(RiskVetoError, match="INSUFFICIENT_CASH"):
            approve_proposal(
                session,
                proposal_id="p2",
                approval_token=p2.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
    finally:
        engine.dispose()


def test_crash_after_broker_accept_recovers_without_duplicate(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker(fill_price_override=Decimal("249.50"))
    try:
        prop = _make_proposal("prop_crash")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="prop_crash",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        with pytest.raises(RuntimeError, match="Simulated crash"):
            process_outbox_once(
                sf,
                broker,
                now_utc=BASE_UTC,
                market_price_fn=lambda _s: Decimal("249.50"),
                simulate_crash_after_broker_accept=True,
            )
        assert len(broker.orders) == 1

        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            assert intent.state == OrderState.UNKNOWN_OUTCOME.value

        recovered = process_outbox_once(sf, broker, now_utc=BASE_UTC)
        assert len(recovered) == 1
        assert len(broker.orders) == 1
        assert process_outbox_once(sf, broker, now_utc=BASE_UTC) == []

        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            assert intent.state == OrderState.FILLED.value
            assert intent.filled_qty == 40
            assert len(session.scalars(select(FillRow)).all()) == 1
            res = session.scalars(select(CashReservationRow)).one()
            assert res.status == "CONSUMED"
            assert res.amount == ZERO
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_persistent_unknown_outcome_freezes_for_manual_review(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker(simulate_timeout_after_accept=True, simulate_lost_lookup=True)
    try:
        prop = _make_proposal("prop_lost")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="prop_lost",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        process_outbox_once(sf, broker, now_utc=BASE_UTC)
        with sf() as session:
            assert session.scalars(select(OrderIntentRow)).one().state == (
                OrderState.UNKNOWN_OUTCOME.value
            )

        process_outbox_once(sf, broker, now_utc=BASE_UTC)
        assert len(broker.orders) == 1  # Never blindly resubmitted.
        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            assert intent.state == OrderState.FROZEN_MANUAL_REVIEW.value
            assert session.scalars(select(OutboxEventRow)).one().status == "FAILED"
    finally:
        engine.dispose()


def test_partial_fill_then_completion_with_fees_no_double_count(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker(
        fill_price_override=Decimal("249.00"),
        partial_fill_qty=15,
        charge_estimated_fees=True,
    )
    try:
        prop = _make_proposal(
            "prop_part",
            quantity=40,
            price_cap=Decimal("250.00"),
            cash_required=Decimal("10020.00"),
            estimated_fees=Decimal("20.00"),
        )
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="prop_part",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        process_outbox_once(sf, broker, now_utc=BASE_UTC)
        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            res = session.scalars(select(CashReservationRow)).one()
            assert intent.state == OrderState.PARTIAL_FILL.value
            assert intent.filled_qty == 15
            assert res.status == "ACTIVE"
            assert ZERO < res.amount < Decimal("10020.00")
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
            broker_oid = intent.broker_order_id
            assert broker_oid is not None

        # Repeated reconciliation with no new fills must be a no-op.
        assert process_outbox_once(sf, broker, now_utc=BASE_UTC) == []

        broker.complete_order(broker_oid, fill_price=Decimal("250.00"), fees=Decimal("12.50"))
        assert len(process_outbox_once(sf, broker, now_utc=BASE_UTC)) == 1
        assert process_outbox_once(sf, broker, now_utc=BASE_UTC) == []

        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            res = session.scalars(select(CashReservationRow)).one()
            acct = session.get(AccountRow, "acct_1")
            assert acct is not None
            assert intent.state == OrderState.FILLED.value
            assert intent.filled_qty == 40
            assert intent.total_fees == Decimal("20.00")  # 7.50 + 12.50
            assert intent.avg_fill_price == Decimal("249.63")  # (15*249 + 25*250) / 40 = 249.625
            assert res.status == "CONSUMED"
            assert res.amount == ZERO
            assert acct.cash == Decimal("100000.00") - Decimal("9985.00") - Decimal("20.00")
            assert len(session.scalars(select(FillRow)).all()) == 2
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_halt_blocks_approvals_and_submissions_preserving_state(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker()
    try:
        p1 = _make_proposal("p_pre")
        p2 = _make_proposal("p_post")
        with sf() as session:
            create_proposal(session, p1, owner_id="u1", chat_id="c1")
            create_proposal(session, p2, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="p_pre",
                approval_token=p1.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            set_halt(session, True, reason="drawdown breach")
            session.commit()

        with sf() as session, pytest.raises(SystemHaltedError):
            approve_proposal(
                session,
                proposal_id="p_post",
                approval_token=p2.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )

        assert process_outbox_once(sf, broker, now_utc=BASE_UTC) == []
        assert broker.orders == {}
        with sf() as session:
            assert session.scalars(select(OrderIntentRow)).one().state == OrderState.APPROVED.value
            assert session.scalars(select(CashReservationRow)).one().status == "ACTIVE"
            set_halt(session, False, reason="cleared")
            session.commit()

        assert len(process_outbox_once(sf, broker, now_utc=BASE_UTC)) == 1
        assert len(broker.orders) == 1
    finally:
        engine.dispose()


def test_unauthorized_live_disabled_and_reject_safeguards(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    try:
        prop = _make_proposal("p_auth")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            session.commit()

        with sf() as session:
            with pytest.raises(LiveTradingDisabledError):
                approve_proposal(
                    session,
                    proposal_id="p_auth",
                    approval_token=prop.approval_token,
                    actor_id="u1",
                    chat_id="c1",
                    account_id="acct_1",
                    mode=TradingMode.LIVE_DISABLED,
                    now_utc=BASE_UTC,
                )
            for token, actor, chat, acct, mode in (
                ("wrong", "u1", "c1", "acct_1", TradingMode.PAPER),
                (prop.approval_token, "intruder", "c1", "acct_1", TradingMode.PAPER),
                (prop.approval_token, "u1", "other_chat", "acct_1", TradingMode.PAPER),
                (prop.approval_token, "u1", "c1", "other_acct", TradingMode.PAPER),
                (prop.approval_token, "u1", "c1", "acct_1", TradingMode.SANDBOX),
            ):
                with pytest.raises(UnauthorizedApprovalError):
                    approve_proposal(
                        session,
                        proposal_id="p_auth",
                        approval_token=token,
                        actor_id=actor,
                        chat_id=chat,
                        account_id=acct,
                        mode=mode,
                        now_utc=BASE_UTC,
                    )

            reject_proposal(
                session,
                proposal_id="p_auth",
                actor_id="u1",
                chat_id="c1",
                reason="changed mind",
                now_utc=BASE_UTC,
            )
            session.commit()

            with pytest.raises(ValidationError, match="rejected"):
                approve_proposal(
                    session,
                    proposal_id="p_auth",
                    approval_token=prop.approval_token,
                    actor_id="u1",
                    chat_id="c1",
                    account_id="acct_1",
                    mode=TradingMode.PAPER,
                    now_utc=BASE_UTC,
                )
    finally:
        engine.dispose()


def test_price_cap_violation_cancels_and_releases_reservation(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker()
    try:
        prop = _make_proposal("p_cap", price_cap=Decimal("250.00"))
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="p_cap",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        process_outbox_once(sf, broker, now_utc=BASE_UTC, market_price_fn=lambda _s: Decimal("255"))
        assert broker.orders == {}
        with sf() as session:
            assert session.scalars(select(OrderIntentRow)).one().state == OrderState.CANCELLED.value
            res = session.scalars(select(CashReservationRow)).one()
            assert res.status == "RELEASED"
            assert res.amount == ZERO
            assert get_available_cash(session, "acct_1") == Decimal("100000.00")
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_alembic_upgrade_head_on_empty_sqlite(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "migrated.db"
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    engine = make_engine(f"sqlite:///{db_file}")
    try:
        tables = set(inspect(engine).get_table_names())
        expected = set(Base.metadata.tables.keys())
        assert expected.issubset(tables)
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")
    engine = make_engine(f"sqlite:///{db_file}")
    try:
        tables = set(inspect(engine).get_table_names())
        assert set(Base.metadata.tables.keys()).isdisjoint(tables)
    finally:
        engine.dispose()


def test_submitted_order_reconciles_to_filled(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    broker = PaperBroker(fill_price_override=Decimal("249.50"), partial_fill_qty=0)
    try:
        prop = _make_proposal("prop_sub")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="prop_sub",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        process_outbox_once(sf, broker, now_utc=BASE_UTC)
        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            assert intent.state == OrderState.SUBMITTED.value
            broker_oid = intent.broker_order_id
            assert broker_oid is not None

        assert process_outbox_once(sf, broker, now_utc=BASE_UTC) == []
        broker.complete_order(broker_oid, fill_price=Decimal("249.50"))
        assert len(process_outbox_once(sf, broker, now_utc=BASE_UTC)) == 1
        with sf() as session:
            assert session.scalars(select(OrderIntentRow)).one().state == OrderState.FILLED.value
            row = session.get(ProposalRow, "prop_sub")
            assert row is not None and row.state == OrderState.FILLED.value
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_filled_with_empty_fills_freezes_and_keeps_reservation(tmp_path: Path) -> None:
    class _EmptyFilledBroker:
        def __init__(self) -> None:
            self._resp: BrokerOrderResponse | None = None

        def submit_order(self, req: BrokerOrderRequest) -> BrokerOrderResponse:
            self._resp = BrokerOrderResponse(
                broker_order_id="bad-1",
                client_order_id=req.client_order_id,
                status=OrderState.FILLED,
                filled_qty=req.quantity,
                fills=[],
            )
            return self._resp

        def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderResponse | None:
            return self._resp

        def cancel_order(self, broker_order_id: str) -> BrokerOrderResponse:
            assert self._resp is not None
            return self._resp

    sf, engine = _setup_db(tmp_path)
    try:
        prop = _make_proposal("prop_bad_fill")
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            approve_proposal(
                session,
                proposal_id="prop_bad_fill",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
            session.commit()

        process_outbox_once(sf, _EmptyFilledBroker(), now_utc=BASE_UTC)
        with sf() as session:
            intent = session.scalars(select(OrderIntentRow)).one()
            res = session.scalars(select(CashReservationRow)).one()
            assert intent.state == OrderState.FROZEN_MANUAL_REVIEW.value
            assert res.status == "ACTIVE"
            assert res.amount == Decimal("10000.00")
            assert session.scalars(select(FillRow)).all() == []
            row = session.get(ProposalRow, "prop_bad_fill")
            assert row is not None and row.state == OrderState.FROZEN_MANUAL_REVIEW.value
            _assert_ledger_conserved(session, "acct_1", Decimal("100000.00"))
    finally:
        engine.dispose()


def test_expired_resurrection_and_invalid_proposals_blocked(tmp_path: Path) -> None:
    sf, engine = _setup_db(tmp_path)
    try:
        prop = _make_proposal("prop_resurrect", expires_at_utc=BASE_UTC + timedelta(minutes=5))
        with sf() as session:
            create_proposal(session, prop, owner_id="u1", chat_id="c1")
            session.commit()
        with sf() as session:
            with pytest.raises(ApprovalExpiredError):
                approve_proposal(
                    session,
                    proposal_id="prop_resurrect",
                    approval_token=prop.approval_token,
                    actor_id="u1",
                    chat_id="c1",
                    account_id="acct_1",
                    mode=TradingMode.PAPER,
                    now_utc=BASE_UTC + timedelta(minutes=5),
                )
            session.commit()
        with sf() as session, pytest.raises(ApprovalExpiredError, match="already expired"):
            approve_proposal(
                session,
                proposal_id="prop_resurrect",
                approval_token=prop.approval_token,
                actor_id="u1",
                chat_id="c1",
                account_id="acct_1",
                mode=TradingMode.PAPER,
                now_utc=BASE_UTC,
            )
        with sf() as session:
            for bad in (
                _make_proposal("b_tok", token="   "),
                _make_proposal("b_qty", quantity=0, cash_required=ZERO),
                _make_proposal("b_px", price_cap=ZERO, cash_required=ZERO),
                _make_proposal("b_cash", cash_required=Decimal("100.00")),
                _make_proposal("b_stop").model_copy(update={"stop_price": Decimal("250.00")}),
                _make_proposal("b_exp", expires_at_utc=BASE_UTC - timedelta(minutes=1)),
            ):
                with pytest.raises(ValidationError):
                    create_proposal(session, bad, owner_id="u1", chat_id="c1")

            sell_prop = _make_proposal("p_sell").model_copy(update={"side": Side.SELL})
            create_proposal(session, sell_prop, owner_id="u1", chat_id="c1")
            session.commit()
            with pytest.raises(ValidationError, match="SELL execution"):
                approve_proposal(
                    session,
                    proposal_id="p_sell",
                    approval_token=sell_prop.approval_token,
                    actor_id="u1",
                    chat_id="c1",
                    account_id="acct_1",
                    mode=TradingMode.PAPER,
                    now_utc=BASE_UTC,
                )
    finally:
        engine.dispose()


def test_paper_broker_json_state_roundtrip_and_guards(tmp_path: Path) -> None:
    state_file = tmp_path / "broker.json"
    b1 = PaperBroker(fill_price_override=Decimal("249.00"))
    req = BrokerOrderRequest(
        client_order_id="dp-rt-1",
        account_id="acct_1",
        symbol="ACME-SYN",
        side=Side.BUY,
        quantity=10,
        price_cap=Decimal("250.00"),
        stop_price=Decimal("240.00"),
    )
    resp = b1.submit_order(req)
    b1.save_state(state_file)

    b2 = PaperBroker()
    b2.load_state(state_file)
    assert b2.get_order_by_client_id("dp-rt-1") == resp
    with pytest.raises(KeyError):
        b2.cancel_order("missing")

    b_rej = PaperBroker(simulate_reject_reason="margin")
    rej = b_rej.submit_order(req.model_copy(update={"client_order_id": "dp-rej-1"}))
    assert rej.status == OrderState.REJECTED
    assert b_rej.complete_order(rej.broker_order_id).status == OrderState.REJECTED
