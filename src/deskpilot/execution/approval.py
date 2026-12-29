"""Atomic proposal creation, approval, rejection, cash reservation, and halt controls."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deskpilot.contracts import (
    ZERO,
    AgentVerdict,
    ApprovalExpiredError,
    DuplicateApprovalError,
    FrozenModel,
    LiveTradingDisabledError,
    OrderState,
    ProposalSnapshot,
    RiskVetoError,
    Side,
    SystemHaltedError,
    TradingMode,
    UnauthorizedApprovalError,
    ValidationError,
    ensure_utc,
    round_paise,
    utc_now,
)
from deskpilot.db.models import (
    AccountRow,
    ApprovalRow,
    CashReservationRow,
    LedgerEntryRow,
    OrderEventRow,
    OrderIntentRow,
    OutboxEventRow,
    PositionRow,
    ProposalRow,
    SystemStateRow,
)
from deskpilot.db.session import begin_immediate


class ApprovalResult(FrozenModel):
    order_intent_id: str
    client_order_id: str
    state: str
    duplicate: bool
    message: str


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _client_order_id(proposal_id: str) -> str:
    if len(proposal_id) <= 125:
        return f"dp-{proposal_id}"
    return f"dp-{_hash_token(proposal_id)[:32]}"


def _maybe_for_update[T: tuple[Any, ...]](
    stmt: Select[T], session: Session, *, skip_locked: bool = False
) -> Select[T]:
    opts_stmt = stmt.execution_options(populate_existing=True)
    if session.get_bind().dialect.name == "sqlite":
        return opts_stmt
    return opts_stmt.with_for_update(skip_locked=skip_locked)


def set_halt(session: Session, halted: bool, reason: str = "") -> SystemStateRow:
    begin_immediate(session)
    row = session.get(SystemStateRow, 1)
    now = utc_now()
    if row is None:
        row = SystemStateRow(id=1, halted=halted, halt_reason=reason, updated_at_utc=now)
        session.add(row)
    else:
        row.halted = halted
        row.halt_reason = reason
        row.updated_at_utc = now
    session.flush()
    return row


def is_halted(session: Session) -> tuple[bool, str]:
    row = session.get(SystemStateRow, 1)
    if row is None:
        return False, ""
    return row.halted, row.halt_reason


def get_available_cash(session: Session, account_id: str) -> Decimal:
    account = session.get(AccountRow, account_id)
    if account is None:
        raise ValidationError(f"Unknown account: {account_id}")
    stmt = select(CashReservationRow.amount).where(
        CashReservationRow.account_id == account_id,
        CashReservationRow.status == "ACTIVE",
    )
    # ponytail: sums active reservations in Python for exact Decimal on SQLite;
    # switch to SQL SUM on PostgreSQL if active reservation count grows large.
    reserved = sum(session.scalars(stmt).all(), ZERO)
    return round_paise(account.cash - reserved)


def create_proposal(
    session: Session,
    snapshot: ProposalSnapshot,
    owner_id: str = "local_user",
    chat_id: str = "local_chat",
) -> ProposalRow:
    if snapshot.mode == TradingMode.LIVE_DISABLED:
        raise LiveTradingDisabledError("Real-money execution is disabled.")
    if not snapshot.approval_token.strip():
        raise ValidationError("Approval token must not be blank.")
    as_of_utc = ensure_utc(snapshot.as_of_utc)
    expires_at_utc = ensure_utc(snapshot.expires_at_utc)
    # Strict `<`: cli.py demo constructs an already-expired fixture with expires == as_of.
    if expires_at_utc < as_of_utc:
        raise ValidationError("Proposal expires_at_utc must not precede as_of_utc.")
    price_cap = round_paise(snapshot.price_cap)
    stop_price = round_paise(snapshot.stop_price)
    cash_required = round_paise(snapshot.cash_required)
    estimated_fees = round_paise(snapshot.estimated_fees)
    if snapshot.quantity <= 0:
        raise ValidationError("Proposal quantity must be positive.")
    if price_cap <= ZERO:
        raise ValidationError("Proposal price_cap must be positive.")
    if estimated_fees < ZERO:
        raise ValidationError("Proposal estimated_fees must be non-negative.")
    if snapshot.side == Side.BUY:
        if stop_price >= price_cap:
            raise ValidationError("BUY stop_price must be below price_cap.")
        if cash_required < round_paise(Decimal(snapshot.quantity) * price_cap):
            raise ValidationError("BUY cash_required must cover quantity * price_cap.")
    row = ProposalRow(
        proposal_id=snapshot.proposal_id,
        snapshot_id=snapshot.snapshot_id,
        account_id=snapshot.account_id,
        owner_id=owner_id,
        chat_id=chat_id,
        mode=snapshot.mode.value,
        variant=snapshot.variant.value,
        symbol=snapshot.symbol,
        masked_symbol=snapshot.masked_symbol,
        side=snapshot.side.value,
        as_of_utc=as_of_utc,
        expires_at_utc=expires_at_utc,
        holding_sessions=snapshot.holding_sessions,
        exit_policy=snapshot.exit_policy,
        quantity=snapshot.quantity,
        price_cap=price_cap,
        stop_price=stop_price,
        cash_required=cash_required,
        estimated_fees=estimated_fees,
        planned_loss=round_paise(snapshot.planned_loss),
        gap_loss=round_paise(snapshot.gap_loss),
        gap_price=round_paise(snapshot.gap_price),
        binding_constraint=snapshot.binding_constraint,
        model_probability=snapshot.model_probability,
        ai_verdict=snapshot.ai_verdict.value,
        risk_passed=snapshot.risk_passed,
        disagreement_note=snapshot.disagreement_note,
        evidence_ids_json=json.dumps(snapshot.evidence_ids),
        approval_token_hash=_hash_token(snapshot.approval_token),
        state=OrderState.AWAITING_APPROVAL.value,
        is_simulated=snapshot.is_simulated,
        created_at_utc=utc_now(),
    )
    session.add(row)
    session.flush()
    return row


def _duplicate_result(existing: OrderIntentRow) -> ApprovalResult:
    return ApprovalResult(
        order_intent_id=existing.order_intent_id,
        client_order_id=existing.client_order_id,
        state=existing.state,
        duplicate=True,
        message="Duplicate approval ignored; returning original order intent.",
    )


def _flush_or_duplicate(session: Session, proposal_id: str) -> ApprovalResult | None:
    """Flush; on a uniqueness race, roll back and return the winning approval."""
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        winner = session.scalars(
            select(OrderIntentRow).where(OrderIntentRow.proposal_id == proposal_id)
        ).one_or_none()
        if winner is not None:
            return _duplicate_result(winner)
        raise DuplicateApprovalError("Conflicting approval or idempotency key.") from exc
    return None


def approve_proposal(
    session: Session,
    *,
    proposal_id: str,
    approval_token: str,
    actor_id: str,
    chat_id: str,
    account_id: str,
    mode: TradingMode,
    now_utc: datetime | None = None,
    idempotency_key: str | None = None,
    allow_exit: bool = False,
) -> ApprovalResult:
    if mode == TradingMode.LIVE_DISABLED:
        raise LiveTradingDisabledError("Real-money execution is disabled.")

    now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    begin_immediate(session)

    prop_stmt = _maybe_for_update(
        select(ProposalRow).where(ProposalRow.proposal_id == proposal_id), session
    )
    proposal = session.scalars(prop_stmt).one_or_none()
    if proposal is None:
        raise ValidationError(f"Unknown proposal: {proposal_id}")
    if proposal.mode == TradingMode.LIVE_DISABLED.value:
        raise LiveTradingDisabledError("Real-money execution is disabled.")

    token_ok = bool(approval_token.strip()) and hmac.compare_digest(
        _hash_token(approval_token), proposal.approval_token_hash
    )
    if (
        not token_ok
        or actor_id != proposal.owner_id
        or chat_id != proposal.chat_id
        or account_id != proposal.account_id
        or mode.value != proposal.mode
    ):
        raise UnauthorizedApprovalError("Approval credentials, scope, or mode mismatch.")

    existing_intent = session.scalars(
        select(OrderIntentRow).where(OrderIntentRow.proposal_id == proposal_id)
    ).one_or_none()
    if existing_intent is not None:
        return _duplicate_result(existing_intent)

    if proposal.state == OrderState.REJECTED.value:
        raise ValidationError("Proposal was already rejected.")
    if proposal.state == OrderState.EXPIRED.value:
        raise ApprovalExpiredError(f"Proposal {proposal_id} is already expired.")
    if proposal.state != OrderState.AWAITING_APPROVAL.value:
        raise ValidationError(
            f"Proposal {proposal_id} is in non-approvable state {proposal.state}."
        )

    halted, halt_reason = is_halted(session)
    if halted:
        raise SystemHaltedError(f"System halted: {halt_reason or 'kill switch active'}")

    if now >= proposal.expires_at_utc:
        proposal.state = OrderState.EXPIRED.value
        session.flush()
        raise ApprovalExpiredError(f"Proposal {proposal_id} expired at {proposal.expires_at_utc}.")

    is_exit = proposal.side == Side.SELL.value
    if is_exit:
        if not allow_exit:
            raise ValidationError("SELL execution not yet enabled; long-only entry path only")
        held = session.scalars(
            select(PositionRow.quantity).where(
                PositionRow.account_id == account_id, PositionRow.symbol == proposal.symbol
            )
        ).one_or_none()
        if (held or 0) < proposal.quantity:
            raise RiskVetoError("SELL quantity exceeds the held position.")
    if proposal.expires_at_utc < proposal.as_of_utc:
        raise ValidationError("Proposal expires_at_utc precedes as_of_utc.")
    if not proposal.risk_passed or proposal.ai_verdict != AgentVerdict.PASS.value:
        raise RiskVetoError(
            f"Proposal vetoed (risk={proposal.risk_passed}, ai_verdict={proposal.ai_verdict})."
        )
    if proposal.quantity <= 0 or proposal.price_cap <= ZERO or proposal.cash_required < ZERO:
        raise RiskVetoError("Invalid order quantity, price cap, or cash requirement.")
    if not is_exit and proposal.stop_price >= proposal.price_cap:
        raise RiskVetoError("BUY stop_price must be below price_cap.")
    if not is_exit and proposal.cash_required < round_paise(
        Decimal(proposal.quantity) * proposal.price_cap
    ):
        raise RiskVetoError("BUY cash_required must cover quantity * price_cap.")

    acct_stmt = _maybe_for_update(
        select(AccountRow).where(AccountRow.account_id == account_id), session
    )
    account = session.scalars(acct_stmt).one_or_none()
    if account is None:
        raise ValidationError(f"Unknown account: {account_id}")

    available = get_available_cash(session, account_id)
    if available < proposal.cash_required:
        raise RiskVetoError("INSUFFICIENT_CASH")

    order_intent_id = f"oi_{uuid.uuid4().hex}"
    client_order_id = _client_order_id(proposal.proposal_id)

    session.add(
        ApprovalRow(
            approval_id=f"ap_{uuid.uuid4().hex}",
            proposal_id=proposal.proposal_id,
            actor_id=actor_id,
            chat_id=chat_id,
            account_id=account_id,
            mode=mode.value,
            decision="APPROVED",
            idempotency_key=idempotency_key,
            decided_at_utc=now,
        )
    )
    session.add(
        CashReservationRow(
            reservation_id=f"res_{uuid.uuid4().hex}",
            proposal_id=proposal.proposal_id,
            account_id=account_id,
            amount=proposal.cash_required,
            status="ACTIVE",
            created_at_utc=now,
            updated_at_utc=now,
        )
    )
    session.add(
        OrderIntentRow(
            order_intent_id=order_intent_id,
            proposal_id=proposal.proposal_id,
            client_order_id=client_order_id,
            account_id=account_id,
            symbol=proposal.symbol,
            side=proposal.side,
            mode=mode.value,
            quantity=proposal.quantity,
            price_cap=proposal.price_cap,
            stop_price=proposal.stop_price,
            state=OrderState.APPROVED.value,
            filled_qty=0,
            total_fees=ZERO,
            created_at_utc=now,
            updated_at_utc=now,
        )
    )
    # The models have no ORM relationships, so insert the intent before rows that reference it.
    duplicate = _flush_or_duplicate(session, proposal_id)
    if duplicate is not None:
        return duplicate
    session.add(
        OrderEventRow(
            order_intent_id=order_intent_id,
            from_state=OrderState.AWAITING_APPROVAL.value,
            to_state=OrderState.APPROVED.value,
            detail="Approved atomically and cash reserved.",
            created_at_utc=now,
        )
    )
    session.add(
        LedgerEntryRow(
            account_id=account_id,
            entry_type="RESERVE",
            cash_delta=ZERO,
            reserved_delta=proposal.cash_required,
            shares_delta=0,
            symbol=proposal.symbol,
            ref_id=order_intent_id,
            note=f"Reserved for {proposal.proposal_id}",
            created_at_utc=now,
        )
    )
    session.add(
        OutboxEventRow(
            event_id=f"ob_{uuid.uuid4().hex}",
            event_type="SUBMIT_ORDER",
            ref_id=order_intent_id,
            payload_json=json.dumps(
                {"order_intent_id": order_intent_id, "client_order_id": client_order_id}
            ),
            status="PENDING",
            attempts=0,
            created_at_utc=now,
        )
    )
    proposal.state = OrderState.APPROVED.value

    duplicate = _flush_or_duplicate(session, proposal_id)
    if duplicate is not None:
        return duplicate

    return ApprovalResult(
        order_intent_id=order_intent_id,
        client_order_id=client_order_id,
        state=OrderState.APPROVED.value,
        duplicate=False,
        message="Approved and queued for submission.",
    )


def reject_proposal(
    session: Session,
    *,
    proposal_id: str,
    actor_id: str,
    chat_id: str,
    account_id: str | None = None,
    mode: TradingMode | None = None,
    reason: str = "",
    now_utc: datetime | None = None,
) -> ProposalRow:
    if mode == TradingMode.LIVE_DISABLED:
        raise LiveTradingDisabledError("Real-money execution is disabled.")
    now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    begin_immediate(session)
    proposal = session.scalars(
        _maybe_for_update(
            select(ProposalRow).where(ProposalRow.proposal_id == proposal_id), session
        )
    ).one_or_none()
    if proposal is None:
        raise ValidationError(f"Unknown proposal: {proposal_id}")
    if proposal.mode == TradingMode.LIVE_DISABLED.value:
        raise LiveTradingDisabledError("Real-money execution is disabled.")
    if (
        actor_id != proposal.owner_id
        or chat_id != proposal.chat_id
        or (account_id is not None and account_id != proposal.account_id)
        or (mode is not None and mode.value != proposal.mode)
    ):
        raise UnauthorizedApprovalError("Reject actor, chat, account, or mode mismatch.")

    existing_intent = session.scalars(
        select(OrderIntentRow).where(OrderIntentRow.proposal_id == proposal_id)
    ).one_or_none()
    if existing_intent is not None:
        raise DuplicateApprovalError(f"Proposal {proposal_id} already approved.")
    if proposal.state == OrderState.EXPIRED.value:
        raise ApprovalExpiredError(f"Proposal {proposal_id} is already expired.")
    if proposal.state not in (OrderState.AWAITING_APPROVAL.value, OrderState.REJECTED.value):
        raise ValidationError(f"Proposal {proposal_id} cannot be rejected from {proposal.state}.")

    # ponytail: reject reason is not persisted yet (no column on ProposalRow/ApprovalRow).
    _ = reason
    proposal.state = OrderState.REJECTED.value
    existing_approval = session.scalars(
        select(ApprovalRow).where(ApprovalRow.proposal_id == proposal_id)
    ).one_or_none()
    if existing_approval is None:
        session.add(
            ApprovalRow(
                approval_id=f"ap_{uuid.uuid4().hex}",
                proposal_id=proposal.proposal_id,
                actor_id=actor_id,
                chat_id=chat_id,
                account_id=proposal.account_id,
                mode=proposal.mode,
                decision="REJECTED",
                idempotency_key=None,
                decided_at_utc=now,
            )
        )
    session.flush()
    return proposal
