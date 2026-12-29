"""AI autopilot: agents choose trades on real NSE prices using MegaBull virtual money only.

Python code, not the agents, owns sizing, loss limits, stops, and the kill switch.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import Counter, deque
from collections.abc import Callable, Sequence
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from deskpilot.agents.graph import run_decision_graph
from deskpilot.agents.providers import AgentProvider
from deskpilot.agents.tools import MarketSnapshot
from deskpilot.contracts import (
    IST,
    ZERO,
    AgentVerdict,
    DeskPilotError,
    OrderState,
    ProposalSnapshot,
    Side,
    SizingResult,
    TradingMode,
    Variant,
    floor_tick,
    format_ist,
    round_paise,
    utc_now,
)
from deskpilot.db.models import (
    AccountRow,
    AutopilotRecordRow,
    OrderIntentRow,
    PositionRow,
    ProposalRow,
)
from deskpilot.execution.approval import (
    approve_proposal,
    create_proposal,
    get_available_cash,
    is_halted,
    reject_proposal,
)
from deskpilot.execution.megabull import MegaBullClient
from deskpilot.execution.megabull_broker import MegaBullBroker
from deskpilot.execution.worker import process_outbox_once
from deskpilot.math.fees import DEFAULT_NSE_DELIVERY_FEES, estimate_round_trip_cost
from deskpilot.math.sizing import SizingInput, compute_position_size
from deskpilot.research.live_data import TrendSignal, load_signals

log = logging.getLogger(__name__)

ACCOUNT_ID = "megabull_virtual"
OWNER_ID = "ai_agents"
CHAT_ID = "autopilot"
WATCHLIST = (
    "RELIANCE",
    "TCS",
    "INFY",
    "HDFCBANK",
    "ICICIBANK",
    "SBIN",
    "ITC",
    "LT",
    "BHARTIARTL",
    "HINDUNILVR",
)

TICK_S = 60
SCAN_EVERY = timedelta(minutes=15)
MARKET_OPEN, MARKET_CLOSE = time(9, 15), time(15, 30)
ENTRY_START, ENTRY_END = time(9, 20), time(15, 10)
ORDER_TTL = timedelta(minutes=10)

RISK_FRACTION = Decimal("0.005")
SYMBOL_CAP = Decimal("0.10")
TOTAL_CAP = Decimal("0.50")
MAX_DAILY_LOSS = Decimal("0.02")
MAX_DRAWDOWN = Decimal("0.10")
MAX_POSITIONS = 5
MAX_AI_DECISIONS_PER_DAY = 10
MAX_AI_DECISIONS_PER_SCAN = 2
MAX_AI_ATTEMPTS = 2
# The rule and this stop distance were chosen on 2016-2021 NSE prices and checked on 2022-2026.
# Tighter stops and fixed 5- or 20-session holds lost money after costs in the later period.
STOP_ATR = 4
EXIT_POLICY = "Sell at the stop or after a close below the 200-day average"
SIGNAL_RETRY = timedelta(minutes=5)
MAX_PRICE_JUMP = Decimal("0.15")

_ACTIVE_STATES = (
    OrderState.APPROVED.value,
    OrderState.PENDING_SUBMISSION.value,
    OrderState.SUBMITTED.value,
    OrderState.UNKNOWN_OUTCOME.value,
    OrderState.PARTIAL_FILL.value,
    OrderState.FROZEN_MANUAL_REVIEW.value,
)

SignalLoader = Callable[..., list[TrendSignal]]


def market_is_open(now: datetime) -> bool:
    """Weekday session hours. On exchange holidays MegaBull itself refuses orders."""
    local = now.astimezone(IST)
    return local.weekday() < 5 and MARKET_OPEN <= local.time() < MARKET_CLOSE


def _entries_allowed(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and ENTRY_START <= local.time() < ENTRY_END


def _day_start(now: datetime) -> datetime:
    return now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)


def _dec(value: object) -> Decimal:
    return Decimal(str(value or 0))


class Autopilot:
    def __init__(
        self,
        client: MegaBullClient,
        provider: AgentProvider,
        session_factory: sessionmaker[Session],
        *,
        watchlist: Sequence[str] = WATCHLIST,
        signal_loader: SignalLoader = load_signals,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.client = client
        self.provider = provider
        self.sf = session_factory
        self.broker = MegaBullBroker(client, session_factory)
        self.watchlist = tuple(watchlist)
        self._load_signals = signal_loader
        self._clock = clock
        self._signals: tuple[str, list[TrendSignal]] = ("", [])
        self._signals_tried: datetime | None = None
        self._tick_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._scan_requested = False
        self._last_scan: datetime | None = None
        self.enabled = True
        self._log: deque[dict[str, str]] = deque(maxlen=60)
        self._live: dict[str, Any] = {
            "activity": "Starting",
            "last_update_ist": None,
            "last_error": None,
            "prices": [],
            "positions": [],
            "account": None,
        }

    # --- Control ---

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def request_scan(self) -> None:
        self._scan_requested = True
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._wake.wait(TICK_S)
            self._wake.clear()

    def _note(self, message: str) -> None:
        log.info(message)
        self._log.appendleft({"at_ist": format_ist(self._clock()), "message": message})

    # --- One cycle ---

    def tick(self) -> None:
        """Refresh prices, settle orders, manage exits, then let the agents look for entries."""
        with self._tick_lock:
            try:
                self._tick()
                self._live["last_error"] = None
            except Exception as exc:  # Keep the loop alive; a failed cycle never trades.
                detail = str(exc) if isinstance(exc, DeskPilotError) else type(exc).__name__
                if detail != self._live["last_error"]:
                    self._note(f"Cycle failed: {detail}")
                log.debug("Autopilot cycle failed", exc_info=True)
                self._live["last_error"] = detail
            finally:
                self._live["activity"] = "Waiting"

    def _tick(self) -> None:
        now = self._clock()
        self._live["activity"] = "Updating prices and account"
        equity, cash_left, prices = self._refresh(now)
        scan_requested, self._scan_requested = self._scan_requested, False

        if not market_is_open(now):
            if scan_requested:
                self._note("Scan skipped: the market is closed.")
            return
        with self.sf() as session:
            halted, _ = is_halted(session)
        if halted:
            if scan_requested:
                self._note("Scan skipped: the kill switch is on.")
            return

        self._settle_orders(now, prices)
        self._refresh_signals(now)
        self._manage_exits(now, prices)
        if not self.enabled:
            return
        due = self._last_scan is None or now - self._last_scan >= SCAN_EVERY
        if (due or scan_requested) and _entries_allowed(now):
            self._last_scan = now
            self._scan(now, equity, cash_left, prices)
            self._refresh(self._clock())

    def _refresh_signals(self, now: datetime) -> None:
        """Load today's trend signals once. A failure must not stop the stop-loss checks."""
        day = now.astimezone(IST).date().isoformat()
        if self._signals[0] == day:
            return
        self._signals = ("", [])  # Never trade on yesterday's signals.
        if self._signals_tried is not None and now - self._signals_tried < SIGNAL_RETRY:
            return
        self._signals_tried = now
        self._live["activity"] = "Reading trends from real price history"
        try:
            self._signals = (day, self._load_signals(self.watchlist, now=now))
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DeskPilotError) else type(exc).__name__
            self._note(f"Price history unavailable, stops still active: {detail}")

    def _broker_quantities(self) -> tuple[dict[str, int], list[dict[str, Any]]]:
        rows = [r for r in [*self.client.holdings(), *self.client.positions()] if r.get("qty")]
        held: dict[str, int] = {}
        for row in rows:
            token = str(row.get("instrumentToken"))
            held[token] = held.get(token, 0) + int(row["qty"])
        return held, rows

    def _refresh(self, now: datetime) -> tuple[Decimal, Decimal, dict[str, Decimal]]:
        account = self.client.account()
        self._held, rows = self._broker_quantities()
        quotes = {symbol: self.client.quote(symbol) for symbol in self.watchlist}
        prices = {symbol: quote.price for symbol, quote in quotes.items()}
        by_token = {quote.token: quote.price for quote in quotes.values()}

        unrealized = ZERO
        positions = []
        for row in rows:
            token = str(row["instrumentToken"])
            last = by_token.get(token) or self.client.quote(token).price
            profit = round_paise((last - _dec(row.get("priceAvg"))) * int(row["qty"]))
            unrealized += profit
            positions.append(
                {
                    "symbol": str(row.get("instrumentName")),
                    "quantity": int(row["qty"]),
                    "avg_price": str(row.get("priceAvg")),
                    "last_price": str(last),
                    "unrealized_pnl": str(profit),
                }
            )
        equity = round_paise(_dec(account["virtualMoney"]) + unrealized)
        cash_left = round_paise(_dec(account["virtualMoneyLeft"]))
        daily_loss, drawdown = self._record_equity(now, equity, cash_left)

        self._live.update(
            last_update_ist=format_ist(now),
            prices=[
                {"symbol": s, "price": str(q.price), "exchange": q.exchange}
                for s, q in quotes.items()
            ],
            positions=positions,
            account={
                "equity": str(equity),
                "available": str(cash_left),
                "unrealized_pnl": str(unrealized),
                "daily_loss_pct": float(daily_loss),
                "drawdown_pct": float(drawdown),
            },
        )
        return equity, cash_left, prices

    def _record_equity(
        self, now: datetime, equity: Decimal, cash_left: Decimal
    ) -> tuple[Decimal, Decimal]:
        with self.sf() as session:
            values = [
                (row.created_at_utc, Decimal(json.loads(row.payload_json)["equity"]))
                for row in session.scalars(
                    select(AutopilotRecordRow)
                    .where(AutopilotRecordRow.kind == "equity")
                    .order_by(AutopilotRecordRow.record_id)
                )
            ]
            today = [value for at, value in values if at >= _day_start(now)]
            peak = max([equity, *(value for _, value in values)])
            start = today[0] if today else (values[-1][1] if values else equity)
            daily_loss = max(ZERO, (start - equity) / start) if start > 0 else ZERO
            drawdown = max(ZERO, (peak - equity) / peak) if peak > 0 else ZERO
            # Keep the day's opening value plus new peaks; that is all the limits need.
            if not today or equity == peak and equity > max(value for _, value in values):
                opening = start if not today else equity
                session.add(
                    AutopilotRecordRow(
                        kind="equity",
                        symbol="",
                        proposal_id="",
                        payload_json=json.dumps({"equity": str(opening)}),
                        created_at_utc=now,
                    )
                )
            row = session.get(AccountRow, ACCOUNT_ID)
            if row is None:
                row = AccountRow(
                    account_id=ACCOUNT_ID,
                    mode=TradingMode.PAPER.value,
                    cash=cash_left,
                    equity=equity,
                )
                session.add(row)
            row.equity = equity
            row.daily_loss_pct = daily_loss
            row.drawdown_pct = drawdown
            row.updated_at_utc = now
            session.commit()
        return daily_loss, drawdown

    # --- Orders and exits ---

    def _settle_orders(self, now: datetime, prices: dict[str, Decimal]) -> None:
        def last_price(symbol: str) -> Decimal:
            return prices.get(symbol, ZERO)

        process_outbox_once(self.sf, self.broker, now_utc=now, market_price_fn=last_price)
        with self.sf() as session:
            stale = list(
                session.scalars(
                    select(OrderIntentRow).where(
                        OrderIntentRow.account_id == ACCOUNT_ID,
                        OrderIntentRow.state == OrderState.SUBMITTED.value,
                        OrderIntentRow.created_at_utc < now - ORDER_TTL,
                    )
                )
            )
        for intent in stale:
            if intent.broker_order_id:
                self.broker.cancel_order(intent.broker_order_id)
                self._note(f"{intent.symbol}: cancelled an order that did not fill in time.")
        if stale:
            process_outbox_once(self.sf, self.broker, now_utc=now, market_price_fn=last_price)

    def _manage_exits(self, now: datetime, prices: dict[str, Decimal]) -> None:
        """Sell on a stop or a broken trend. Rule-based so AI outages cannot block it."""
        signals = {signal.symbol: signal for signal in self._signals[1]}
        with self.sf() as session:
            positions = list(
                session.scalars(
                    select(PositionRow).where(
                        PositionRow.account_id == ACCOUNT_ID, PositionRow.quantity > 0
                    )
                )
            )
            intents = list(
                session.scalars(
                    select(OrderIntentRow)
                    .where(OrderIntentRow.account_id == ACCOUNT_ID)
                    .order_by(OrderIntentRow.created_at_utc)
                )
            )
        for pos in positions:
            mine = [i for i in intents if i.symbol == pos.symbol]
            entry = next((i for i in reversed(mine) if i.side == Side.BUY.value), None)
            recent_exit = any(
                i.side == Side.SELL.value
                and (i.state in _ACTIVE_STATES or i.created_at_utc > now - ORDER_TTL)
                for i in mine
            )
            price = prices.get(pos.symbol)
            if entry is None or price is None or recent_exit:
                continue
            signal = signals.get(pos.symbol)
            if price <= entry.stop_price:
                reason = f"Stop hit: ₹{price} is at or below ₹{entry.stop_price}"
            elif signal is not None and not signal.in_uptrend:
                reason = f"Trend broken: closed at ₹{signal.last_close} below its 200-day average"
            else:
                continue
            if self._held.get(self.client.resolve(pos.symbol), 0) < pos.quantity:
                self._note(
                    f"{pos.symbol}: exit skipped, MegaBull holds fewer shares than expected."
                )
                continue
            self._exit(now, pos, entry, price, reason)

    def _exit(
        self, now: datetime, pos: PositionRow, entry: OrderIntentRow, price: Decimal, reason: str
    ) -> None:
        price = round_paise(price)
        proposal = ProposalSnapshot(
            proposal_id=f"exit_{now.astimezone(IST):%Y%m%d_%H%M}_{pos.symbol}",
            snapshot_id=f"exit_{uuid.uuid4().hex[:12]}",
            account_id=ACCOUNT_ID,
            symbol=pos.symbol,
            masked_symbol=pos.symbol,
            side=Side.SELL,
            as_of_utc=now,
            expires_at_utc=now + ORDER_TTL,
            exit_policy="Market sell",
            quantity=pos.quantity,
            price_cap=price,
            stop_price=entry.stop_price,
            cash_required=ZERO,
            estimated_fees=ZERO,
            planned_loss=ZERO,
            gap_loss=ZERO,
            gap_price=price,
            binding_constraint="exit",
            ai_verdict=AgentVerdict.PASS,
            risk_passed=True,
            disagreement_note=reason,
            approval_token=uuid.uuid4().hex,
            is_simulated=False,
        )
        self._submit(now, proposal, price)
        self._save_decision(now, pos.symbol, "EXIT", reason, proposal_id=proposal.proposal_id)

    def _submit(self, now: datetime, proposal: ProposalSnapshot, price: Decimal) -> str:
        """Create and approve in one transaction, submit, and return the order state."""
        with self.sf() as session:
            create_proposal(session, proposal, owner_id=OWNER_ID, chat_id=CHAT_ID)
            approve_proposal(
                session,
                proposal_id=proposal.proposal_id,
                approval_token=proposal.approval_token,
                actor_id=OWNER_ID,
                chat_id=CHAT_ID,
                account_id=ACCOUNT_ID,
                mode=TradingMode.PAPER,
                now_utc=now,
                allow_exit=proposal.side is Side.SELL,
            )
            session.commit()
        process_outbox_once(self.sf, self.broker, now_utc=now, market_price_fn=lambda _s: price)
        with self.sf() as session:
            intent = session.scalars(
                select(OrderIntentRow).where(OrderIntentRow.proposal_id == proposal.proposal_id)
            ).one()
        detail = f" ({intent.error_message})" if intent.error_message else ""
        self._note(
            f"{intent.symbol}: virtual {intent.side} {intent.quantity} -> {intent.state}{detail}"
        )
        return intent.state

    # --- Entries ---

    def _today_records(self, now: datetime) -> list[AutopilotRecordRow]:
        with self.sf() as session:
            return list(
                session.scalars(
                    select(AutopilotRecordRow).where(
                        AutopilotRecordRow.kind.in_(("decision", "exit")),
                        AutopilotRecordRow.created_at_utc >= _day_start(now),
                    )
                )
            )

    def _scan(
        self, now: datetime, equity: Decimal, cash_left: Decimal, prices: dict[str, Decimal]
    ) -> None:
        if not self._signals[1]:
            self._note("Scan skipped: no price history for today yet.")
            return
        today = self._today_records(now)
        errors = Counter(
            row.symbol for row in today if json.loads(row.payload_json)["outcome"] == "ERROR"
        )
        # An invalid AI reply gets one more attempt. Any other decision, or a sale, stands today.
        decided = {
            row.symbol for row in today if json.loads(row.payload_json)["outcome"] != "ERROR"
        } | {symbol for symbol, count in errors.items() if count >= MAX_AI_ATTEMPTS}
        ai_reviews = sum(1 for row in today if row.kind == "decision" and row.proposal_id)
        reviewed = 0
        for signal in self._signals[1]:
            if reviewed >= MAX_AI_DECISIONS_PER_SCAN or self._stop.is_set() or not self.enabled:
                break
            if not signal.can_buy or signal.symbol in decided:
                continue
            if ai_reviews + reviewed >= MAX_AI_DECISIONS_PER_DAY:
                break
            attempt = errors[signal.symbol] + 1
            if self._review(self._clock(), signal, equity, cash_left, prices, attempt):
                reviewed += 1
                self._refresh(self._clock())
        if not reviewed:
            self._note("Scan finished: no new stocks to review.")

    def _size(
        self, signal: TrendSignal, cap: Decimal, stop: Decimal, equity: Decimal, cash: Decimal
    ) -> SizingResult:
        with self.sf() as session:
            account = session.get(AccountRow, ACCOUNT_ID)
            assert account is not None
            positions = {
                p.symbol: p
                for p in session.scalars(
                    select(PositionRow).where(
                        PositionRow.account_id == ACCOUNT_ID, PositionRow.quantity > 0
                    )
                )
            }
            pending = [
                i
                for i in session.scalars(
                    select(OrderIntentRow).where(
                        OrderIntentRow.account_id == ACCOUNT_ID,
                        OrderIntentRow.state.in_(_ACTIVE_STATES),
                        OrderIntentRow.side == Side.BUY.value,
                    )
                )
            ]
            available = min(cash, get_available_cash(session, ACCOUNT_ID))
            daily_loss, drawdown = account.daily_loss_pct, account.drawdown_pct
        invested = sum((p.quantity * p.avg_cost for p in positions.values()), ZERO)
        invested += sum((i.quantity * i.price_cap for i in pending), ZERO)
        busy = set(positions) | {i.symbol for i in pending}
        room = max(ZERO, equity * TOTAL_CAP - invested)
        token = self.client.resolve(signal.symbol)
        reference_qty = max(1, int(equity * SYMBOL_CAP / cap))
        friction = round_paise(estimate_round_trip_cost(reference_qty, cap, cap) / reference_qty)
        return compute_position_size(
            SizingInput(
                equity=equity,
                cash_available=max(ZERO, available),
                risk_fraction=RISK_FRACTION,
                price_cap=cap,
                stop_price=stop,
                round_trip_friction_per_share=friction,
                exposure_cap_fraction=SYMBOL_CAP,
                liquidity_cap_shares=signal.adv_20d_shares // 100,
                portfolio_cap_shares=0 if len(busy) >= MAX_POSITIONS else int(room / cap),
                daily_loss_pct=daily_loss,
                max_daily_loss_pct=MAX_DAILY_LOSS,
                drawdown_pct=drawdown,
                max_drawdown_pct=MAX_DRAWDOWN,
                has_duplicate_exposure=signal.symbol in busy or bool(self._held.get(token)),
                fee_schedule=DEFAULT_NSE_DELIVERY_FEES,
            )
        )

    def _review(
        self,
        now: datetime,
        signal: TrendSignal,
        equity: Decimal,
        cash_left: Decimal,
        prices: dict[str, Decimal],
        attempt: int,
    ) -> bool:
        """Size one candidate, run the agent debate, and trade on PASS. True if agents ran."""
        symbol = signal.symbol
        price = prices[symbol]
        last_close = Decimal(str(signal.last_close))
        if abs(price / last_close - 1) > MAX_PRICE_JUMP:
            self._save_decision(now, symbol, "BLOCKED", "Price jump suggests a corporate action.")
            return False
        cap = max(floor_tick(price * Decimal("1.001")), floor_tick(price))
        stop = floor_tick(cap - STOP_ATR * Decimal(str(round(signal.atr_inr, 2))))
        if not ZERO < stop < cap:
            self._save_decision(now, symbol, "BLOCKED", "No valid stop price.")
            return False
        sizing = self._size(signal, cap, stop, equity, cash_left)
        if sizing.q_final <= 0:
            self._note(f"{symbol}: blocked by risk limits ({', '.join(sizing.veto_reasons)}).")
            self._save_decision(now, symbol, "BLOCKED", ", ".join(sizing.veto_reasons))
            return False

        self._live["activity"] = f"AI agents are debating {symbol}"
        snapshot = MarketSnapshot(
            snapshot_id=f"{now.astimezone(IST):%m%d%H%M}_{signal.masked_symbol[-3:]}",
            masked_symbol=signal.masked_symbol,
            cutoff_utc=now,
            relative_session=0,
            price_cap=cap,
            stop_price=stop,
            friction_per_share=sizing.round_trip_friction_per_share,
            quantity=sizing.q_final,
            features={
                **signal.features,
                "round_trip_cost_pct": round(float(sizing.round_trip_friction_per_share / cap), 5),
                "live_move_since_close": round(float(price / last_close - 1), 4),
                "planned_loss_pct_equity": round(float(sizing.planned_loss_at_stop / equity), 5),
                "gap_loss_pct_equity": round(float(sizing.gap_loss_at_shock / equity), 5),
            },
            model_prob=None,
            adv_20d_shares=signal.adv_20d_shares,
            gap_shock_price=float(sizing.gap_exit_price),
        )
        state = run_decision_graph(snapshot, Variant.D, self.provider)
        verdict = state["final_verdict"]
        review = state["risk_review"]
        if state["final_status"] == "SYSTEM_FAILURE":
            errors = state["validation_errors"]
            reason = f"AI output failed checks: {errors[0] if errors else 'unknown'}"[:300]
        else:
            reason = review.summary if review is not None else ""

        decided_at = self._clock()
        proposal = ProposalSnapshot(
            proposal_id=f"ai_{now.astimezone(IST):%Y%m%d}_{symbol}_{attempt}",
            snapshot_id=snapshot.snapshot_id,
            account_id=ACCOUNT_ID,
            symbol=symbol,
            masked_symbol=signal.masked_symbol,
            as_of_utc=now,
            expires_at_utc=decided_at + ORDER_TTL,
            holding_sessions=0,  # No time limit.
            exit_policy=EXIT_POLICY,
            quantity=sizing.q_final,
            price_cap=cap,
            stop_price=stop,
            cash_required=sizing.total_cash_required,
            estimated_fees=sizing.estimated_entry_fees,
            planned_loss=sizing.planned_loss_at_stop,
            gap_loss=sizing.gap_loss_at_shock,
            gap_price=sizing.gap_exit_price,
            binding_constraint=sizing.binding_constraint,
            ai_verdict=verdict,
            risk_passed=True,
            disagreement_note=reason,
            evidence_ids=[item.evidence_id for item in state["evidence"]],
            approval_token=uuid.uuid4().hex,
            is_simulated=False,
        )
        detail = {
            "bars_until_cutoff": signal.bars,
            "evidence": [item.model_dump(mode="json") for item in state["evidence"]],
            "reports": {
                role: report.model_dump(mode="json") if report is not None else None
                for role, report in (
                    ("bull", state["bull"]),
                    ("bear", state["bear"]),
                    ("bull_rebuttal", state["bull_rebuttal"]),
                    ("bear_rebuttal", state["bear_rebuttal"]),
                    ("risk_manager", review),
                )
            },
            "sizing_breakdown": {
                "risk_budget": str(sizing.risk_budget),
                "q_risk": sizing.q_risk,
                "q_exposure": sizing.q_exposure,
                "q_cash": sizing.q_cash,
                "q_liquidity": sizing.q_liquidity,
                "q_portfolio": sizing.q_portfolio,
                "q_final": sizing.q_final,
                "binding_constraint": sizing.binding_constraint,
            },
        }
        outcome = "ERROR" if state["final_status"] == "SYSTEM_FAILURE" else verdict.value
        # Record first: the symbol then counts as decided today even if a later step fails.
        self._save_decision(
            decided_at, symbol, outcome, reason, proposal_id=proposal.proposal_id, detail=detail
        )
        self._note(f"{symbol}: agents decided {outcome}.")
        if verdict is AgentVerdict.PASS and self.enabled and _entries_allowed(decided_at):
            self._submit(decided_at, proposal, self.client.quote(symbol).price)
        else:
            with self.sf() as session:
                create_proposal(session, proposal, owner_id=OWNER_ID, chat_id=CHAT_ID)
                reject_proposal(
                    session, proposal_id=proposal.proposal_id, actor_id=OWNER_ID, chat_id=CHAT_ID
                )
                session.commit()
        return True

    def _save_decision(
        self,
        now: datetime,
        symbol: str,
        outcome: str,
        reason: str,
        *,
        proposal_id: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self.sf() as session:
            session.add(
                AutopilotRecordRow(
                    kind="exit" if outcome == "EXIT" else "decision",
                    symbol=symbol,
                    proposal_id=proposal_id,
                    payload_json=json.dumps(
                        {"outcome": outcome, "reason": reason, "detail": detail}
                    ),
                    created_at_utc=now,
                )
            )
            session.commit()

    # --- Read side for the web UI ---

    def status(self) -> dict[str, Any]:
        now = self._clock()
        with self.sf() as session:
            rows = list(
                session.scalars(
                    select(AutopilotRecordRow)
                    .where(AutopilotRecordRow.kind.in_(("decision", "exit")))
                    .order_by(AutopilotRecordRow.record_id.desc())
                    .limit(30)
                )
            )
            states: dict[str, str] = {
                proposal_id: state
                for proposal_id, state in session.execute(
                    select(ProposalRow.proposal_id, ProposalRow.state).where(
                        ProposalRow.proposal_id.in_([r.proposal_id for r in rows])
                    )
                ).tuples()
            }
            stops = {
                symbol: str(stop)
                for symbol, stop in session.execute(
                    select(OrderIntentRow.symbol, OrderIntentRow.stop_price)
                    .where(
                        OrderIntentRow.account_id == ACCOUNT_ID,
                        OrderIntentRow.side == Side.BUY.value,
                    )
                    .order_by(OrderIntentRow.created_at_utc)
                ).tuples()
            }
        decisions = []
        for row in rows:
            payload = json.loads(row.payload_json)
            decisions.append(
                {
                    "at_ist": format_ist(row.created_at_utc),
                    "symbol": row.symbol,
                    "outcome": payload["outcome"],
                    "reason": payload["reason"],
                    "order_state": states.get(row.proposal_id),
                }
            )
        return {
            **self._live,
            "positions": [
                {**p, "stop_price": stops.get(p["symbol"])} for p in self._live["positions"]
            ],
            "enabled": self.enabled,
            "market_open": market_is_open(now),
            "provider": self.provider.name,
            "model": self.provider.model,
            "signals": {
                s.symbol: "BUY" if s.can_buy else "HOLD" if s.in_uptrend else "DOWN"
                for s in self._signals[1]
            },
            "decisions": decisions,
            "log": list(self._log),
        }

    def proposal_detail(self, proposal_id: str) -> dict[str, Any] | None:
        with self.sf() as session:
            row = session.scalars(
                select(AutopilotRecordRow)
                .where(AutopilotRecordRow.proposal_id == proposal_id)
                .order_by(AutopilotRecordRow.record_id.desc())
            ).first()
        detail = json.loads(row.payload_json).get("detail") if row is not None else None
        return detail if isinstance(detail, dict) else None
