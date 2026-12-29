"""Mocked-HTTP tests for the MegaBull virtual-money client."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from deskpilot.cli import main
from deskpilot.contracts import DeskPilotError, Side, ValidationError
from deskpilot.execution.megabull import MegaBullClient, MegaBullConfig

KEY = "fake-megabull-key"
CSV_URL = "https://megabull-open.s3.us-east-1.amazonaws.com/Instrument.csv"
CSV_TEXT = (
    '"tradingSymbol","instrumentName","instrumentToken"\n'
    '"RELIANCE","RELIANCE","738561"\n"DUP","DUP","1"\n"DUP","DUP","2"\n'
)


class FakeMegaBull:
    def __init__(self, **overrides: object) -> None:
        self.seen: list[httpx.Request] = []
        self.replies: dict[str, object] = {
            "/api/marketwatch/instruments": {"downloadUrl": CSV_URL},
            "/api/marketwatch/ltp/738561": {
                "instrumentToken": "738561",
                "displayName": "RELIANCE",
                "exchange": "NSE",
                "ltp": 1234.55,
            },
            "/api/order/buysell": {"id": 7, "status": "PENDING"},
            "/api/order/bulk/cancel": [{"id": 7, "status": "SUCCESS"}],
            "/api/user/my": {"emailId": "a@b.test", "virtualMoney": 500000.0},
        }
        self.replies.update(overrides)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if str(request.url) == CSV_URL:
            return httpx.Response(200, text=CSV_TEXT)
        reply = self.replies[request.url.path]
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    def client(self) -> MegaBullClient:
        return MegaBullClient(MegaBullConfig(api_key=KEY), transport=httpx.MockTransport(self))


def test_quote_is_exact_and_key_only_goes_to_api_host() -> None:
    fake = FakeMegaBull()
    with fake.client() as client:
        assert client.quote("reliance").price == Decimal("1234.55")
    for request in fake.seen:
        expected = KEY if request.url.host == "api.megabull.in" else None
        assert request.headers.get("api-key") == expected
    assert {r.url.host for r in fake.seen} == {"api.megabull.in", httpx.URL(CSV_URL).host}
    assert KEY not in repr(MegaBullConfig(api_key=KEY))


@pytest.mark.parametrize("bad", [None, 0, -1, "12", True])
def test_quote_rejects_bad_prices(bad: object) -> None:
    fake = FakeMegaBull(**{"/api/marketwatch/ltp/738561": {"ltp": bad}})
    with fake.client() as client, pytest.raises(DeskPilotError):
        client.quote("738561")


def test_unknown_and_ambiguous_symbols_are_refused() -> None:
    with FakeMegaBull().client() as client:
        with pytest.raises(ValidationError, match="Unknown"):
            client.quote("NOPE")
        with pytest.raises(ValidationError, match="several"):
            client.quote("DUP")


@pytest.mark.parametrize(
    "url",
    [
        "http://megabull-open.s3.us-east-1.amazonaws.com/x.csv",
        "https://megabull-open.s3.evil.test/x.csv",
        "https://evil.test/x.csv",
    ],
)
def test_untrusted_instrument_url_is_refused(url: str) -> None:
    fake = FakeMegaBull(**{"/api/marketwatch/instruments": {"downloadUrl": url}})
    with fake.client() as client, pytest.raises(DeskPilotError, match="address"):
        client.instruments()
    assert len(fake.seen) == 1


def test_order_payloads_and_cancel() -> None:
    fake = FakeMegaBull()
    with fake.client() as client:
        client.place_order(symbol="RELIANCE", side=Side.BUY, quantity=2)
        market = json.loads(fake.seen[-1].content)
        client.place_order(
            symbol="RELIANCE",
            side=Side.SELL,
            quantity=1,
            limit_price=Decimal("1200.5"),
            duration="MIS",
        )
        limit = json.loads(fake.seen[-1].content)
        client.cancel_order(7)
        assert json.loads(fake.seen[-1].content) == [7]
        assert "emailId" not in client.account()
    assert market == {
        "instrumentToken": "738561",
        "qty": 2,
        "type": "BUY",
        "duration": "CNC",
        "orderType": "MKT",
        "price": 0,
    }
    assert (limit["type"], limit["duration"], limit["orderType"]) == ("SELL", "MIS", "LIMIT")
    assert limit["price"] == 1200.5


@pytest.mark.parametrize(
    ("quantity", "limit"), [(0, None), (-1, None), (10_000, None), (True, None), (1, Decimal("0"))]
)
def test_invalid_orders_never_reach_the_network(quantity: int, limit: Decimal | None) -> None:
    fake = FakeMegaBull()
    with fake.client() as client, pytest.raises(ValidationError):
        client.place_order(symbol="RELIANCE", side=Side.BUY, quantity=quantity, limit_price=limit)
    assert fake.seen == []


def test_failed_cancel_and_api_errors_are_reported_without_the_key() -> None:
    rejected = httpx.Response(401, json={"message": [f"Invalid or expired API key {KEY}"]})
    fake = FakeMegaBull(
        **{
            "/api/order/bulk/cancel": [{"id": 7, "status": "FAILED", "msg": "not pending"}],
            "/api/user/my": rejected,
        }
    )
    with fake.client() as client:
        with pytest.raises(DeskPilotError, match="not pending"):
            client.cancel_order(7)
        with pytest.raises(DeskPilotError, match="Generate a new key") as exc:
            client.account()
        assert KEY not in str(exc.value)


def test_dropped_connection_is_retried_for_reads_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deskpilot.execution.megabull.GET_RETRY_DELAYS_S", (0.0, 0.0))
    fake, calls = FakeMegaBull(), []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if len(calls) < 3 or request.method == "POST":
            raise httpx.ConnectError("getaddrinfo failed", request=request)
        return fake(request)

    config = MegaBullConfig(api_key=KEY)
    with MegaBullClient(config, transport=httpx.MockTransport(flaky)) as client:
        assert client.quote("738561").price == Decimal("1234.55")
        with pytest.raises(DeskPilotError):
            client.place_order(symbol="738561", side=Side.BUY, quantity=1)
    assert calls == ["GET", "GET", "GET", "POST"]


def test_order_timeout_is_not_retried_and_warns() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    config = MegaBullConfig(api_key=KEY)
    with (
        MegaBullClient(config, transport=httpx.MockTransport(handler)) as client,
        pytest.raises(DeskPilotError, match="check your orders"),
    ):
        client.place_order(symbol="738561", side=Side.BUY, quantity=1)
    assert calls == 1


def test_cli_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("deskpilot.cli.load_env_file", lambda: None)
    monkeypatch.delenv("DESKPILOT_MEGABULL_API_KEY", raising=False)
    assert main(["paper", "account"]) == 1
    assert "DESKPILOT_MEGABULL_API_KEY" in capsys.readouterr().err
