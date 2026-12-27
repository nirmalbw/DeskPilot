"""Crash-recoverable outbox worker with idempotent broker reconciliation."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from deskpilot.contracts import (
    ZERO,
    OrderState,
    Side,
    TradingMode,
    ensure_utc,
    round_paise,
    utc_now,
)
from deskpilot.db.models import (
    AccountRow,
    CashReservationRow,
    FillRow,
    LedgerEntryRow,
    OrderEventRow,
    OrderIntentRow,
    OutboxEventRow,
    PositionRow,
    ProposalRow,
)
from deskpilot.db.session import begin_immediate
from deskpilot.execution.approval import _maybe_for_update, is_halted
from deskpilot.execution.broker import BrokerAdapter, BrokerOrderRequest, BrokerOrderResponse

_TERMINAL_STATES = (
    OrderState.FILLED.value,
    OrderState.CANCELLED.value,
    OrderState.REJECTED.value,
    OrderState.FROZEN_MANUAL_REVIEW.value,
)
_RECONCILE_STATES = (
    OrderState.PENDING_SUBMISSION.value,
    OrderState.UNKNOWN_OUTCOME.value,
    OrderState.SUBMITTED.value,
    OrderState.PARTIAL_FILL.value,
)
_PROPOSAL_SYNC_STATES = (
    OrderState.PARTIAL_FILL.value,
    OrderState.FILLED.value,
    OrderState.CANCELLED.value,
    OrderState.REJECTED.value,
    OrderState.FROZEN_MANUAL_REVIEW.value,
)
_REGRESS_BLOCKED = {
    OrderState.PARTIAL_FILL.value: {
        OrderState.APPROVED.value,
        OrderState.PENDING_SUBMISSION.value,
        OrderState.SUBMITTED.value,
    },
    OrderState.SUBMITTED.value: {
        OrderState.APPROVED.value,
        OrderState.PENDING_SUBMISSION.value,
    },
}


def _sync_proposal_state(session: Session, proposal_id: str, state: str) -> None:
    if state not in _PROPOSAL_SYNC_STATES:
        return
    proposal = session.get(ProposalRow, proposal_id)
    if proposal is not None and proposal.state != OrderState.EXPIRED.value:
        proposal.state = state


def _record_transition(
    session: Session,
    intent: OrderIntentRow,
    to_state: str,
    detail: str,
    now: datetime,
) -> None:
    if intent.state != to_state:
        session.add(
            OrderEventRow(
                order_intent_id=intent.order_intent_id,
                from_state=intent.state,
                to_state=to_state,
                detail=detail,
                created_at_utc=now,
            )
        )
        intent.state = to_state
    intent.updated_at_utc = now


def _mark_outbox(
    session: Session,
    order_intent_id: str,
    status: str,
    now: datetime,
    last_error: str = "",
) -> None:
    events = session.scalars(
        select(OutboxEventRow).where(
            OutboxEventRow.ref_id == order_intent_id,
            OutboxEventRow.status == "PENDING",
        )
    ).all()
    for ev in events:
        ev.status = status
        ev.last_error = last_error
        ev.processed_at_utc = now


def _cancel_and_release(
    session: Session,
    intent: OrderIntentRow,
    reason: str,
    now: datetime,
    *,
    mark_proposal_expired: bool = False,
) -> None:
    _record_transition(session, intent, OrderState.CANCELLED.value, reason, now)
    intent.error_message = reason
    res = session.scalars(
        select(CashReservationRow).where(CashReservationRow.proposal_id == intent.proposal_id)
    ).one_or_none()
    if res is not None and res.status == "ACTIVE":
        release_amt = res.amount
        res.amount = ZERO
        res.status = "RELEASED"
        res.updated_at_utc = now
        session.add(
            LedgerEntryRow(
                account_id=intent.account_id,
                entry_type="RELEASE",
                cash_delta=ZERO,
                reserved_delta=-release_amt,
                shares_delta=0,
                symbol=intent.symbol,
                ref_id=intent.order_intent_id,
                note=reason,
                created_at_utc=now,
            )
        )
    if mark_proposal_expired:
        proposal = session.get(ProposalRow, intent.proposal_id)
        if proposal is not None:
            proposal.state = OrderState.EXPIRED.value
    else:
        _sync_proposal_state(session, intent.proposal_id, OrderState.CANCELLED.value)
    _mark_outbox(session, intent.order_intent_id, "DONE", now, last_error=reason)


def _freeze_intent(
    session: Session,
    intent: OrderIntentRow,
    reason: str,
    now: datetime,
) -> None:
    """Freeze intent for manual review while leaving any active reservation untouched."""
    _record_transition(session, intent, OrderState.FROZEN_MANUAL_REVIEW.value, reason, now)
    intent.error_message = reason
    _sync_proposal_state(session, intent.proposal_id, OrderState.FROZEN_MANUAL_REVIEW.value)
    _mark_outbox(session, intent.order_intent_id, "FAILED", now, last_error=reason)


def _apply_broker_response(
    session: Session,
    intent_id: str,
    resp: BrokerOrderResponse,
    now: datetime,
) -> bool:
    """Apply broker fills and status idempotently; returns True if DB state changed."""
    intent = session.scalars(
        _maybe_for_update(
            select(OrderIntentRow).where(OrderIntentRow.order_intent_id == intent_id), session
        )
    ).one_or_none()
    if intent is None:
        return False
    if intent.state in _TERMINAL_STATES:
        _mark_outbox(session, intent_id, "DONE", now)
        return False
    account = session.scalars(
        _maybe_for_update(
            select(AccountRow).where(AccountRow.account_id == intent.account_id), session
        )
    ).one_or_none()
    if account is None:
        return False

    res = session.scalars(
        _maybe_for_update(
            select(CashReservationRow).where(CashReservationRow.proposal_id == intent.proposal_id),
            session,
        )
    ).one_or_none()
    existing_fill_ids = set(
        session.scalars(
            select(FillRow.broker_fill_id).where(FillRow.order_intent_id == intent_id)
        ).all()
    )
    new_fills = []
    seen_in_resp: set[str] = set()
    for fill in resp.fills:
        if fill.broker_fill_id in existing_fill_ids or fill.broker_fill_id in seen_in_resp:
            continue
        seen_in_resp.add(fill.broker_fill_id)
        new_fills.append(fill)

    if any(f.quantity <= 0 or f.fill_price <= ZERO or f.fees < ZERO for f in new_fills):
        _freeze_intent(session, intent, "Broker fill failed positivity/fee check.", now)
        return True

    projected_qty = intent.filled_qty + sum(f.quantity for f in new_fills)
    if projected_qty > intent.quantity:
        _freeze_intent(
            session,
            intent,
            f"Broker fills exceed intent quantity ({projected_qty} > {intent.quantity}).",
            now,
        )
        return True
    if resp.status in (OrderState.FILLED, OrderState.PARTIAL_FILL) and (
        resp.filled_qty > projected_qty
    ):
        _freeze_intent(
            session,
            intent,
            f"Broker filled_qty ({resp.filled_qty}) exceeds fill records ({projected_qty}).",
            now,
        )
        return True
    if resp.status == OrderState.FILLED and (
        projected_qty != intent.quantity or resp.filled_qty != intent.quantity
    ):
        _freeze_intent(
            session,
            intent,
            f"Broker reported FILLED without full fills ({projected_qty}/{intent.quantity}).",
            now,
        )
        return True
    if resp.status == OrderState.PARTIAL_FILL and projected_qty == 0:
        _freeze_intent(session, intent, "Broker reported PARTIAL_FILL with zero fill records.", now)
        return True

    pos = session.scalars(
        select(PositionRow).where(
            PositionRow.account_id == intent.account_id,
            PositionRow.symbol == intent.symbol,
        )
    ).one_or_none()

    changed = False
    if intent.broker_order_id is None and resp.broker_order_id:
        intent.broker_order_id = resp.broker_order_id
        changed = True

    old_filled = intent.filled_qty
    running_filled = old_filled
    for fill in new_fills:
        changed = True
        fill_price = round_paise(fill.fill_price)
        fees = round_paise(fill.fees)
        session.add(
            FillRow(
                fill_id=f"fl_{uuid.uuid4().hex}",
                broker_fill_id=fill.broker_fill_id,
                order_intent_id=intent_id,
                quantity=fill.quantity,
                fill_price=fill_price,
                fees=fees,
                filled_at_utc=ensure_utc(fill.filled_at_utc),
            )
        )
        notional = round_paise(Decimal(fill.quantity) * fill_price)
        if intent.side == Side.BUY.value:
            cash_delta = -(notional + fees)
            shares_delta = fill.quantity
        else:
            cash_delta = notional - fees
            shares_delta = -fill.quantity

        old_unfilled = max(0, intent.quantity - running_filled)
        running_filled += fill.quantity
        new_unfilled = max(0, intent.quantity - running_filled)

        reserved_delta = ZERO
        if res is not None and res.status == "ACTIVE" and res.amount > ZERO:
            if new_unfilled == 0 or resp.status == OrderState.FILLED:
                new_res_amt = ZERO
            elif old_unfilled > 0:
                ratio = Decimal(new_unfilled) / Decimal(old_unfilled)
                new_res_amt = round_paise(res.amount * ratio)
            else:
                new_res_amt = ZERO
            reserved_delta = new_res_amt - res.amount
            res.amount = new_res_amt
            res.updated_at_utc = now
            if new_unfilled == 0 or resp.status == OrderState.FILLED:
                res.status = "CONSUMED"

        account.cash = round_paise(account.cash + cash_delta)
        account.updated_at_utc = now

        if pos is None:
            pos = PositionRow(
                account_id=intent.account_id,
                symbol=intent.symbol,
                quantity=shares_delta,
                avg_cost=fill_price,
            )
            session.add(pos)
        else:
            new_qty = pos.quantity + shares_delta
            if intent.side == Side.BUY.value and new_qty > 0:
                total_cost = Decimal(pos.quantity) * pos.avg_cost + notional
                pos.avg_cost = round_paise(total_cost / Decimal(new_qty))
            elif new_qty == 0:
                pos.avg_cost = ZERO
            pos.quantity = new_qty

        session.add(
            LedgerEntryRow(
                account_id=intent.account_id,
                entry_type="FILL",
                cash_delta=cash_delta,
                reserved_delta=reserved_delta,
                shares_delta=shares_delta,
                symbol=intent.symbol,
                ref_id=fill.broker_fill_id,
                note=f"Fill {fill.quantity} @ {fill_price} (fees {fees})",
                created_at_utc=now,
            )
        )

    session.flush()
    all_fills = session.scalars(select(FillRow).where(FillRow.order_intent_id == intent_id)).all()
    if all_fills:
        total_qty = sum(f.quantity for f in all_fills)
        total_val = sum((Decimal(f.quantity) * f.fill_price for f in all_fills), ZERO)
        intent.filled_qty = total_qty
        intent.avg_fill_price = round_paise(total_val / Decimal(total_qty))
        intent.total_fees = round_paise(sum((f.fees for f in all_fills), ZERO))

    target_state = resp.status.value
    if target_state == OrderState.UNKNOWN_OUTCOME.value and (
        intent.state != OrderState.PENDING_SUBMISSION.value
    ):
        return changed
    if target_state in _REGRESS_BLOCKED.get(intent.state, set()):
        target_state = intent.state

    if resp.status in (OrderState.CANCELLED, OrderState.REJECTED):
        if res is not None and res.status == "ACTIVE":
            leftover = res.amount
            res.amount = ZERO
            res.status = "RELEASED"
            res.updated_at_utc = now
            if leftover > ZERO:
                session.add(
                    LedgerEntryRow(
                        account_id=intent.account_id,
                        entry_type="RELEASE",
                        cash_delta=ZERO,
                        reserved_delta=-leftover,
                        shares_delta=0,
                        symbol=intent.symbol,
                        ref_id=intent_id,
                        note=resp.reason or f"Released on {target_state}",
                        created_at_utc=now,
                    )
                )
            changed = True
        intent.error_message = resp.reason
    elif resp.status == OrderState.FILLED and res is not None and res.status == "ACTIVE":
        leftover = res.amount
        res.amount = ZERO
        res.status = "CONSUMED"
        res.updated_at_utc = now
        if leftover > ZERO:
            session.add(
                LedgerEntryRow(
                    account_id=intent.account_id,
                    entry_type="RELEASE",
                    cash_delta=ZERO,
                    reserved_delta=-leftover,
                    shares_delta=0,
                    symbol=intent.symbol,
                    ref_id=intent_id,
                    note="Consumed remaining reservation on FILLED",
                    created_at_utc=now,
                )
            )
        changed = True

    if intent.state != target_state:
        _record_transition(
            session,
            intent,
            target_state,
            resp.reason or f"Broker status {target_state}",
            now,
        )
        _sync_proposal_state(session, intent.proposal_id, target_state)
        changed = True

    if resp.status in (
        OrderState.FILLED,
        OrderState.PARTIAL_FILL,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.SUBMITTED,
    ):
        _mark_outbox(session, intent_id, "DONE", now, last_error=resp.reason)

    return changed


def _reconcile_intent(
    session_factory: sessionmaker[Session],
    broker: BrokerAdapter,
    intent_id: str,
    now: datetime,
    *,
    submission_grace_s: float = 0.0,
) -> bool:
    with session_factory() as session:
        intent = session.get(OrderIntentRow, intent_id)
        if intent is None or intent.state in _TERMINAL_STATES:
            return False
        if (
            intent.state == OrderState.PENDING_SUBMISSION.value
            and submission_grace_s > 0
            and (now - intent.updated_at_utc).total_seconds() < submission_grace_s
        ):
            return False
        local_state = intent.state
        client_order_id = intent.client_order_id

    lookup_error = ""
    try:
        resp = broker.get_order_by_client_id(client_order_id)
    except Exception as exc:
        resp = None
        lookup_error = str(exc)

    if resp is not None and resp.status != OrderState.UNKNOWN_OUTCOME:
        with session_factory() as session:
            begin_immediate(session)
            changed = _apply_broker_response(session, intent_id, resp, now)
            session.commit()
            return changed

    if local_state in (OrderState.UNKNOWN_OUTCOME.value, OrderState.PENDING_SUBMISSION.value):
        reason = lookup_error or "Broker outcome unknown after lookup; frozen for manual review."
        with session_factory() as session:
            begin_immediate(session)
            intent = session.scalars(
                _maybe_for_update(
                    select(OrderIntentRow).where(OrderIntentRow.order_intent_id == intent_id),
                    session,
                )
            ).one_or_none()
            if intent is None or intent.state in _TERMINAL_STATES:
                return False
            _freeze_intent(session, intent, reason, now)
            session.commit()
            return True
    return False


def process_outbox_once(
    session_factory: sessionmaker[Session],
    broker: BrokerAdapter,
    *,
    now_utc: datetime | None = None,
    market_price_fn: Callable[[str], Decimal] | None = None,
    simulate_crash_after_broker_accept: bool = False,
    submission_grace_s: float = 0.0,
) -> list[str]:
    """Reconcile in-flight intents first, then process pending fresh outbox submissions.

    Multi-worker PostgreSQL deployments should pass e.g. `submission_grace_s=30.0` so a
    second worker does not freeze another worker's in-flight PENDING_SUBMISSION call.
    """
    now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    processed: list[str] = []

    with session_factory() as session:
        reconcile_ids = list(
            session.scalars(
                select(OrderIntentRow.order_intent_id).where(
                    OrderIntentRow.state.in_(_RECONCILE_STATES)
                )
            ).all()
        )
    for intent_id in reconcile_ids:
        if _reconcile_intent(
            session_factory, broker, intent_id, now, submission_grace_s=submission_grace_s
        ):
            processed.append(intent_id)

    with session_factory() as session:
        pending_events = list(
            session.scalars(
                select(OutboxEventRow)
                .where(
                    OutboxEventRow.event_type == "SUBMIT_ORDER",
                    OutboxEventRow.status == "PENDING",
                )
                .order_by(OutboxEventRow.created_at_utc, OutboxEventRow.event_id)
            ).all()
        )
        pending_pairs = [(ev.event_id, ev.ref_id) for ev in pending_events]

    for event_id, intent_id in pending_pairs:
        req: BrokerOrderRequest | None = None
        with session_factory() as session:
            begin_immediate(session)
            ev = session.scalars(
                _maybe_for_update(
                    select(OutboxEventRow).where(OutboxEventRow.event_id == event_id),
                    session,
                    skip_locked=True,
                )
            ).one_or_none()
            intent = session.scalars(
                _maybe_for_update(
                    select(OrderIntentRow).where(OrderIntentRow.order_intent_id == intent_id),
                    session,
                )
            ).one_or_none()
            if ev is None or ev.status != "PENDING" or intent is None:
                continue
            if intent.state != OrderState.APPROVED.value:
                if intent.state in _TERMINAL_STATES:
                    ev.status = "DONE"
                    ev.processed_at_utc = now
                    session.commit()
                continue

            if intent.mode == TradingMode.LIVE_DISABLED.value:
                _cancel_and_release(session, intent, "Live trading disabled.", now)
                session.commit()
                processed.append(intent_id)
                continue

            halted, _reason = is_halted(session)
            if halted:
                # Preserve approved intent and reservation while kill switch is active.
                session.commit()
                continue

            proposal = session.scalars(
                _maybe_for_update(
                    select(ProposalRow).where(ProposalRow.proposal_id == intent.proposal_id),
                    session,
                )
            ).one_or_none()
            account = session.scalars(
                _maybe_for_update(
                    select(AccountRow).where(AccountRow.account_id == intent.account_id),
                    session,
                )
            ).one_or_none()
            res = session.scalars(
                _maybe_for_update(
                    select(CashReservationRow).where(
                        CashReservationRow.proposal_id == intent.proposal_id
                    ),
                    session,
                )
            ).one_or_none()
            if proposal is None or account is None or res is None:
                _cancel_and_release(session, intent, "Missing proposal/account/reservation.", now)
                session.commit()
                processed.append(intent_id)
                continue
            if res.status != "ACTIVE":
                _cancel_and_release(session, intent, f"Reservation not active ({res.status}).", now)
                session.commit()
                processed.append(intent_id)
                continue

            if now >= proposal.expires_at_utc:
                _cancel_and_release(
                    session,
                    intent,
                    "Proposal expired before submission.",
                    now,
                    mark_proposal_expired=True,
                )
                session.commit()
                processed.append(intent_id)
                continue

            if market_price_fn is not None:
                market_price = market_price_fn(intent.symbol)
                if market_price <= ZERO or (
                    intent.side == Side.BUY.value and market_price > intent.price_cap
                ):
                    _cancel_and_release(
                        session,
                        intent,
                        f"Market price {market_price} exceeds cap {intent.price_cap}.",
                        now,
                    )
                    session.commit()
                    processed.append(intent_id)
                    continue

            other_reserved = sum(
                session.scalars(
                    select(CashReservationRow.amount).where(
                        CashReservationRow.account_id == intent.account_id,
                        CashReservationRow.status == "ACTIVE",
                        CashReservationRow.reservation_id != res.reservation_id,
                    )
                ).all(),
                ZERO,
            )
            if account.cash - other_reserved < res.amount:
                _cancel_and_release(session, intent, "Insufficient cash at submission time.", now)
                session.commit()
                processed.append(intent_id)
                continue

            _record_transition(
                session, intent, OrderState.PENDING_SUBMISSION.value, "Submitting to broker.", now
            )
            ev.attempts += 1
            req = BrokerOrderRequest(
                client_order_id=intent.client_order_id,
                account_id=intent.account_id,
                symbol=intent.symbol,
                side=Side(intent.side),
                quantity=intent.quantity,
                price_cap=intent.price_cap,
                stop_price=intent.stop_price,
                estimated_fees=proposal.estimated_fees,
                mode=TradingMode(intent.mode),
            )
            session.commit()

        assert req is not None
        if simulate_crash_after_broker_accept:
            try:
                broker.submit_order(req)
            finally:
                with session_factory() as session:
                    begin_immediate(session)
                    intent = session.get(OrderIntentRow, intent_id)
                    if intent is not None:
                        _record_transition(
                            session,
                            intent,
                            OrderState.UNKNOWN_OUTCOME.value,
                            "Simulated crash after broker acceptance before local confirmation.",
                            now,
                        )
                        intent.error_message = "Simulated crash after broker acceptance."
                    session.commit()
            raise RuntimeError("Simulated crash after broker acceptance before local confirmation")

        try:
            resp = broker.submit_order(req)
        except Exception as exc:
            with session_factory() as session:
                begin_immediate(session)
                intent = session.get(OrderIntentRow, intent_id)
                if intent is not None:
                    _record_transition(
                        session, intent, OrderState.UNKNOWN_OUTCOME.value, str(exc), now
                    )
                    intent.error_message = str(exc)
                ev = session.get(OutboxEventRow, event_id)
                if ev is not None:
                    ev.last_error = str(exc)
                session.commit()
            processed.append(intent_id)
            continue

        with session_factory() as session:
            begin_immediate(session)
            _apply_broker_response(session, intent_id, resp, now)
            session.commit()
        processed.append(intent_id)

    return processed
