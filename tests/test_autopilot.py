"""End-to-end autopilot tests against a stateful fake MegaBull and scripted agents."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from deskpilot.agents.providers import AgentOutput, GroqProvider, RoleName
from deskpilot.agents.tools import MarketSnapshot
from deskpilot.api.app import create_app
from deskpilot.autopilot import ACCOUNT_ID, Autopilot, market_is_open
from deskpilot.contracts import (
    AgentVerdict,
    Citation,
    EvidenceItem,
    RiskReviewOutput,
    RoleReport,
    ValidationError,
)
from deskpilot.db.models import CashReservationRow, OrderIntentRow, PositionRow
from deskpilot.db.session import init_db, make_engine, make_session_factory
from deskpilot.execution.approval import set_halt
from deskpilot.execution.megabull import MegaBullClient, MegaBullConfig
from deskpilot.research.live_data import TrendSignal, load_signals

CSV_URL = "https://megabull-open.s3.us-east-1.amazonaws.com/Instrument.csv"
MONDAY_11AM = datetime(2026, 12, 28, 5, 30, tzinfo=UTC)


class FakeMegaBull:
    def __init__(self) -> None:
        self.price = 100.0
        self.money = 500_000.0
        self.fill = True
        self.order_failure: str | None = None
        self.held = 0
        self.average = 0.0
        self.orders: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == CSV_URL:
            text = "tradingSymbol,instrumentName,instrumentToken\nAAA,AAA,11\n"
            return httpx.Response(200, text=text)
        path = request.url.path
        reply: Any
        if path.endswith("/instruments"):
            reply = {"downloadUrl": CSV_URL}
        elif "/ltp/" in path:
            reply = {"instrumentToken": "11", "exchange": "NSE", "ltp": self.price}
        elif path == "/api/user/my":
            blocked = self.held * self.average
            reply = {
                "virtualMoney": self.money,
                "virtualMoneyBlocked": blocked,
                "virtualMoneyLeft": self.money - blocked,
            }
        elif path == "/api/holding/my":
            row = {"instrumentToken": "11", "instrumentName": "AAA", "qty": self.held}
            reply = [{**row, "priceAvg": self.average}] if self.held else []
        elif path == "/api/position/my":
            reply = []
        elif path == "/api/order/my":
            reply = {"open": self.orders, "executed": []}
        elif path == "/api/order/bulk/cancel":
            for order in self.orders:
                order["status"] = "CANCELLED"
            reply = [{"status": "SUCCESS"}]
        else:
            return self._place(request)
        return httpx.Response(200, json=reply)

    def _place(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.posts.append(body)
        if self.order_failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.order_failure == "closed":
            return httpx.Response(400, json={"message": ["Market Closed!"]})
        order = {
            "id": len(self.posts),
            "qty": body["qty"],
            "price": body["price"] or self.price,
            "status": "COMPLETE" if self.fill else "PENDING",
        }
        self.orders.append(order)
        if self.fill:
            self.held += body["qty"] if body["type"] == "BUY" else -body["qty"]
            self.average = order["price"]
        return httpx.Response(200, json=order)


class ScriptedAgents:
    name = "scripted"
    model = "scripted-1"
    is_simulated = True

    def __init__(self) -> None:
        self.verdict = AgentVerdict.PASS
        self.bad_citation = False
        self.calls = 0

    def generate_role(
        self,
        role: RoleName,
        snapshot: MarketSnapshot,
        evidence: list[EvidenceItem],
        prior_messages: list[AgentOutput],
        timeout_s: float = 30.0,
    ) -> tuple[AgentOutput, dict[str, int | float]]:
        self.calls += 1
        item = evidence[0]
        value = 999.0 if self.bad_citation else item.value
        citation = Citation(
            evidence_id=item.evidence_id,
            operator="==",
            claimed_value=value,
            unit=item.unit,
            claim="value",
        )
        output: AgentOutput
        if role == "risk_manager":
            output = RiskReviewOutput(
                verdict=self.verdict,
                reason_codes=["TEST"],
                summary="Scripted verdict",
                counterargument="None",
                citations=[citation],
            )
        else:
            output = RoleReport(
                role=role,
                stance="SUPPORT",
                summary="Scripted",
                invalidation_condition="None",
                citations=[citation],
            )
        return output, {"latency_ms": 1.0, "tokens_in": 1, "tokens_out": 1}


def _signal(**changes: Any) -> list[TrendSignal]:
    return [
        TrendSignal(
            symbol="AAA",
            masked_symbol="NSE_001",
            session_date="2026-12-24",
            in_uptrend=changes.get("in_uptrend", True),
            can_buy=changes.get("can_buy", True),
            score=1.0,
            last_close=100.0,
            atr_inr=2.0,
            adv_20d_shares=5_000_000,
            features={"mom_5d": 0.01},
            bars=[],
        )
    ]


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.now = MONDAY_11AM
        self.signals = _signal()
        self.history_down = False
        self.exchange = FakeMegaBull()
        self.agents = ScriptedAgents()
        self.engine = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
        init_db(self.engine)
        self.sf = make_session_factory(self.engine)
        self.client = MegaBullClient(
            MegaBullConfig(api_key="fake-key"), transport=httpx.MockTransport(self.exchange)
        )
        self.pilot = self.new_pilot()

    def new_pilot(self) -> Autopilot:
        return Autopilot(
            self.client,
            self.agents,
            self.sf,
            watchlist=("AAA",),
            signal_loader=self.load_signals,
            clock=lambda: self.now,
        )

    def load_signals(self, *_args: object, **_kwargs: object) -> list[TrendSignal]:
        if self.history_down:
            raise ValidationError("no history")
        return self.signals

    def tick(self, **advance: float) -> None:
        self.now += timedelta(**advance)
        self.pilot.tick()

    def intents(self) -> list[OrderIntentRow]:
        with self.sf() as session:
            query = select(OrderIntentRow).order_by(OrderIntentRow.created_at_utc)
            return list(session.scalars(query))

    def outcomes(self) -> list[str]:
        return [d["outcome"] for d in self.pilot.status()["decisions"]]


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    built = Rig(tmp_path)
    yield built
    built.client.close()
    built.engine.dispose()


def test_pass_buys_once_within_hard_limits(rig: Rig) -> None:
    rig.tick()
    assert rig.pilot.status()["last_error"] is None
    (intent,) = rig.intents()
    assert intent.state == "FILLED"
    (order,) = rig.exchange.posts
    assert (order["type"], order["orderType"], order["duration"]) == ("BUY", "LIMIT", "CNC")
    assert order["qty"] * order["price"] <= 50_000
    loss_at_stop = order["qty"] * (Decimal(str(order["price"])) - intent.stop_price)
    assert loss_at_stop <= 2_500

    rig.tick(minutes=20)
    rig.pilot = rig.new_pilot()  # A restart must not repeat today's decision either.
    rig.tick(minutes=20)
    assert len(rig.exchange.posts) == 1
    assert rig.agents.calls == 5


@pytest.mark.parametrize("verdict", [AgentVerdict.VETO, AgentVerdict.ABSTAIN])
def test_agents_can_refuse_a_trade(rig: Rig, verdict: AgentVerdict) -> None:
    rig.agents.verdict = verdict
    rig.tick()
    assert rig.exchange.posts == []
    assert rig.outcomes() == [verdict.value]


def test_unverifiable_agent_output_never_trades(rig: Rig) -> None:
    rig.agents.bad_citation = True
    rig.tick()
    assert rig.exchange.posts == []
    assert rig.outcomes() == ["ERROR"]
    rig.tick(minutes=16)
    rig.tick(minutes=16)
    assert rig.outcomes() == ["ERROR", "ERROR"]
    assert rig.exchange.posts == []


def test_one_invalid_reply_can_be_retried_later(rig: Rig) -> None:
    rig.agents.bad_citation = True
    rig.tick()
    rig.agents.bad_citation = False
    rig.tick(minutes=16)
    assert rig.outcomes() == ["PASS", "ERROR"]
    rig.tick(minutes=16)
    assert rig.outcomes() == ["PASS", "ERROR"]  # A bought stock is not reviewed again.
    assert len(rig.exchange.posts) == 1


def test_kill_switch_pause_and_closed_market_block_trading(rig: Rig) -> None:
    with rig.sf() as session:
        set_halt(session, True, "test")
        session.commit()
    rig.tick()
    with rig.sf() as session:
        set_halt(session, False)
        session.commit()
    rig.pilot.enabled = False
    rig.tick()
    rig.pilot.enabled = True
    rig.now = MONDAY_11AM + timedelta(hours=8)
    rig.pilot.request_scan()
    rig.tick()
    assert rig.agents.calls == 0
    assert rig.exchange.posts == []
    assert not market_is_open(datetime(2026, 12, 27, 6, 0, tzinfo=UTC))


@pytest.mark.parametrize("trigger", ["stop", "trend"])
def test_exits_sell_the_whole_position_even_when_paused(rig: Rig, trigger: str) -> None:
    rig.tick()
    quantity = rig.exchange.held
    rig.pilot.enabled = False
    rig.tick(minutes=1)
    assert len(rig.exchange.posts) == 1
    if trigger == "stop":
        rig.exchange.price = 90.0
        rig.tick(minutes=1)
    else:
        rig.tick(days=7)
        assert len(rig.exchange.posts) == 1  # Winners have no time limit.
        rig.signals = _signal(in_uptrend=False, can_buy=False)
        rig.tick(days=1)
    assert rig.exchange.posts[-1]["type"] == "SELL"
    assert rig.exchange.posts[-1]["qty"] == quantity
    assert rig.exchange.held == 0
    with rig.sf() as session:
        assert session.scalars(select(PositionRow.quantity)).one() == 0
    rig.tick(minutes=1)
    assert len(rig.exchange.posts) == 2


def test_stops_work_without_price_history_and_no_rebuy_after_a_sale(rig: Rig) -> None:
    rig.tick()
    rig.history_down = True
    rig.tick(days=1)
    rig.exchange.price = 90.0
    rig.tick(minutes=1)
    assert rig.exchange.posts[-1]["type"] == "SELL"
    rig.history_down = False
    rig.tick(minutes=20)
    assert len(rig.exchange.posts) == 2
    assert rig.agents.calls == 5


def test_no_agent_calls_without_an_uptrend(rig: Rig) -> None:
    rig.signals = _signal(can_buy=False)
    rig.tick()
    assert rig.agents.calls == 0
    assert rig.exchange.posts == []


def test_exit_never_oversells_after_a_manual_sale(rig: Rig) -> None:
    rig.tick()
    rig.exchange.held = 1
    rig.exchange.price = 90.0
    rig.tick(minutes=1)
    assert len(rig.exchange.posts) == 1


def test_daily_loss_limit_blocks_before_agents_run(rig: Rig) -> None:
    rig.pilot.enabled = False
    rig.tick()
    rig.pilot.enabled = True
    rig.exchange.money = 489_000.0
    rig.tick(minutes=1)
    assert rig.agents.calls == 0
    assert "DAILY_LOSS_LIMIT" in rig.pilot.status()["decisions"][0]["reason"]


def test_existing_manual_holding_is_not_doubled(rig: Rig) -> None:
    rig.exchange.held, rig.exchange.average = 5, 100.0
    rig.tick()
    assert rig.exchange.posts == []
    assert "DUPLICATE_EXPOSURE" in rig.pilot.status()["decisions"][0]["reason"]


def test_unknown_order_outcome_freezes_instead_of_retrying(rig: Rig) -> None:
    rig.exchange.order_failure = "timeout"
    rig.tick()
    rig.exchange.order_failure = None
    rig.tick(minutes=1)
    rig.tick(minutes=20)
    assert len(rig.exchange.posts) == 1
    assert rig.intents()[0].state == "FROZEN_MANUAL_REVIEW"


def test_refused_order_releases_cash(rig: Rig) -> None:
    rig.exchange.order_failure = "closed"
    rig.tick()
    assert rig.intents()[0].state == "REJECTED"
    assert "Market Closed" in (rig.intents()[0].error_message or "")
    with rig.sf() as session:
        assert session.scalars(select(CashReservationRow.status)).one() == "RELEASED"


def test_unfilled_order_is_cancelled(rig: Rig) -> None:
    rig.exchange.fill = False
    rig.tick()
    assert rig.intents()[0].state == "SUBMITTED"
    rig.tick(minutes=11)
    assert rig.intents()[0].state == "CANCELLED"


def test_api_serves_live_data_and_controls(rig: Rig) -> None:
    rig.tick()
    with TestClient(create_app(autopilot=rig.pilot)) as api:
        assert api.get("/api/health").json()["simulated"] is False
        status = api.get("/api/autopilot").json()
        assert status["prices"] == [{"symbol": "AAA", "price": "100.0", "exchange": "NSE"}]
        (proposal,) = api.get("/api/proposals").json()
        detail = api.get(f"/api/proposals/{proposal['proposal_id']}").json()
        assert detail["reports"]["risk_manager"]["summary"] == "Scripted verdict"
        assert api.get("/api/orders").json()["account"]["account_id"] == ACCOUNT_ID
        assert api.post("/api/worker/run", json={}).status_code == 409
        assert api.post("/api/autopilot", json={"enabled": False}).json()["enabled"] is False


def _snapshot() -> MarketSnapshot:
    return MarketSnapshot(
        snapshot_id="s",
        masked_symbol="NSE_001",
        cutoff_utc=MONDAY_11AM,
        relative_session=0,
        price_cap=Decimal("100"),
        stop_price=Decimal("96"),
        friction_per_share=Decimal("1"),
        quantity=1,
        features={},
        model_prob=0.5,
        adv_20d_shares=1000,
        gap_shock_price=90.0,
    )


def test_groq_waits_for_short_rate_limits_only(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr("deskpilot.agents.providers.time.sleep", waits.append)
    retry_after = iter(["2", "900"])
    transport = httpx.MockTransport(
        lambda _r: httpx.Response(429, headers={"retry-after": next(retry_after, "900")})
    )
    snapshot = _snapshot()
    with pytest.raises(ValueError, match="429"):
        GroqProvider(api_key="k", transport=transport).generate_role("bull", snapshot, [], [])
    assert waits == [2.5]


def test_groq_retry_explains_the_mistake() -> None:
    bodies: list[dict[str, Any]] = []
    good = {"role": "bull", "stance": "ABSTAIN", "summary": "s", "invalidation_condition": "i"}

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        content = good if len(bodies) == 1 else {**good, "citations": []}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(content)}}]}
        )

    provider = GroqProvider(api_key="fake-key", transport=httpx.MockTransport(handler))
    provider.generate_role("bull", _snapshot(), [], [])
    assert len(bodies) == 2
    assert "citations" in bodies[1]["messages"][-1]["content"]


def test_groq_gets_one_chance_to_fix_a_bad_citation() -> None:
    calls = 0
    bad = {
        "role": "bull",
        "stance": "SUPPORT",
        "summary": "s",
        "invalidation_condition": "i",
        "citations": [
            {"evidence_id": "typo", "operator": "==", "claimed_value": 1, "unit": "x", "claim": "c"}
        ],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(bad)}}]})

    provider = GroqProvider(
        api_key="fake-key", transport=httpx.MockTransport(handler), correct_citations=True
    )
    # A repeat offender is returned as is, so the graph's validator still refuses the trade.
    output, _ = provider.generate_role("bull", _snapshot(), [], [])
    assert calls == 2
    assert output.citations[0].evidence_id == "typo"


def _history(request: httpx.Request) -> httpx.Response:
    if request.url.host == "assets.upstox.com":
        row = {
            "segment": "NSE_EQ",
            "instrument_type": "EQ",
            "trading_symbol": "AAA",
            "instrument_key": "NSE_EQ|X",
        }
        return httpx.Response(200, content=gzip.compress(json.dumps([row]).encode()))
    candles = []
    for i in range(300):
        day = date(2026, 12, 28) - timedelta(days=i)
        close = 400 - i + (i * 7) % 11
        candles.append([f"{day}T00:00:00+05:30", close, close + 2, close - 2, close, 1000 + i, 0])
    return httpx.Response(200, json={"data": {"candles": candles}})


def test_real_history_excludes_todays_unfinished_candle() -> None:
    transport = httpx.MockTransport(_history)
    (signal,) = load_signals(("AAA",), now=MONDAY_11AM, transport=transport)
    assert signal.session_date == "2026-12-27"
    assert signal.bars[-1]["date"] == "2026-12-27"
    assert signal.can_buy and signal.in_uptrend  # The fake prices rise steadily.
    with pytest.raises(ValidationError, match="ZZZ"):
        load_signals(("ZZZ",), now=MONDAY_11AM, transport=transport)
