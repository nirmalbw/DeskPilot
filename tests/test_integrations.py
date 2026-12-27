"""Security, authorization, and mocked-HTTP tests for external/safety adapters."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError as PydanticValidationError

from deskpilot.cli import main
from deskpilot.contracts import (
    AgentVerdict,
    DeskPilotError,
    LiveTradingDisabledError,
    ProposalSnapshot,
    Side,
    TradingMode,
    UnauthorizedApprovalError,
    ValidationError,
    Variant,
    format_ist,
)
from deskpilot.execution.live_disabled import LiveComplianceGates, LiveDisabledAdapter
from deskpilot.execution.telegram import (
    CALLBACK_DATA_MAX_BYTES,
    LocalTelegramSimulator,
    TelegramConfig,
    authorize_sender,
    build_proposal_keyboard,
    format_proposal_message,
    parse_callback_action,
    verify_webhook_secret,
)
from deskpilot.execution.upstox_sandbox import UpstoxSandboxClient, UpstoxSandboxConfig


def _make_config(**overrides: object) -> TelegramConfig:
    data: dict[str, object] = {
        "bot_token": "",
        "webhook_secret": "expected-secret-123",
        "allowed_user_id": 1001,
        "allowed_chat_id": 2002,
        "private_chat_only": True,
    }
    data.update(overrides)
    return TelegramConfig.model_validate(data)


def _make_proposal(**overrides: object) -> ProposalSnapshot:
    expires = datetime(2026, 5, 1, 9, 45, 0, tzinfo=UTC)
    data: dict[str, object] = {
        "proposal_id": "prop-001",
        "snapshot_id": "snap-001",
        "account_id": "acct-paper-1",
        "mode": TradingMode.PAPER,
        "variant": Variant.D,
        "symbol": "ACME-SYN",
        "masked_symbol": "SYN_001",
        "side": Side.BUY,
        "as_of_utc": datetime(2026, 5, 1, 9, 30, 0, tzinfo=UTC),
        "expires_at_utc": expires,
        "holding_sessions": 5,
        "exit_policy": "Exit at open t+6 or earlier if stop hit",
        "quantity": 40,
        "price_cap": Decimal("250.00"),
        "stop_price": Decimal("240.00"),
        "cash_required": Decimal("10020.00"),
        "estimated_fees": Decimal("20.00"),
        "planned_loss": Decimal("440.00"),
        "gap_loss": Decimal("840.00"),
        "gap_price": Decimal("230.00"),
        "binding_constraint": "exposure",
        "ai_verdict": AgentVerdict.PASS,
        "risk_passed": True,
        "disagreement_note": "Bear noted elevated volatility",
        "evidence_ids": ["ev-1", "ev-2"],
        "approval_token": "tok_abc123",
        "is_simulated": True,
    }
    data.update(overrides)
    return ProposalSnapshot.model_validate(data)


def _all_open_gates(**overrides: object) -> LiveComplianceGates:
    data: dict[str, object] = {
        "live_enabled": True,
        "kill_switch_engaged": False,
        "broker_eligible": True,
        "sebi_nse_checks_completed": True,
        "static_ip_registered": True,
        "algo_name": "DESKPILOT_V1",
        "max_order_value_inr": Decimal("25000.00"),
        "per_order_exit_approved": True,
        "broker_supported_exit_plan": True,
        "endpoint_url": "https://api-hft.upstox.com/v2/order/place",
    }
    data.update(overrides)
    return LiveComplianceGates.model_validate(data)


# --- Telegram ---


@pytest.mark.parametrize(
    ("header", "expected", "ok"),
    [
        ("expected-secret-123", "expected-secret-123", True),
        ("wrong-secret", "expected-secret-123", False),
        ("sécrét-non-ascii", "expected-secret-123", False),
        ("sécrét-non-ascii", "sécrét-non-ascii", True),
        (None, "expected-secret-123", False),
        ("", "expected-secret-123", False),
        ("anything", "", False),
        ("anything", "   ", False),
        ("", "", False),
        (None, "", False),
    ],
)
def test_verify_webhook_secret(header: str | None, expected: str, ok: bool) -> None:
    assert verify_webhook_secret(header, expected) is ok


def test_telegram_config_rejects_zero_ids() -> None:
    with pytest.raises(ValueError, match="non-zero"):
        _make_config(allowed_user_id=0)
    with pytest.raises(ValueError, match="non-zero"):
        _make_config(allowed_chat_id=0)


def test_authorize_sender_allowlist() -> None:
    cfg = _make_config()
    authorize_sender(1001, 2002, "private", cfg)

    with pytest.raises(UnauthorizedApprovalError):
        authorize_sender(9999, 2002, "private", cfg)
    with pytest.raises(UnauthorizedApprovalError):
        authorize_sender(1001, 9999, "private", cfg)
    with pytest.raises(UnauthorizedApprovalError):
        authorize_sender(1001, 2002, "group", cfg)


def test_format_proposal_message_contains_required_fields() -> None:
    prop = _make_proposal(mode=TradingMode.SANDBOX)
    msg = format_proposal_message(prop)

    assert "SIMULATED" in msg
    assert "SANDBOX" in msg
    assert "ACME-SYN" in msg
    assert "BUY 40" in msg
    assert "250.00" in msg
    assert "10020.00" in msg
    assert "20.00" in msg
    assert "440.00" in msg
    assert "230.00" in msg
    assert "840.00" in msg
    assert "5 sessions" in msg
    assert prop.exit_policy in msg
    assert "ev-1, ev-2" in msg
    assert "Bear noted elevated volatility" in msg
    assert format_ist(prop.expires_at_utc) in msg
    assert "IST" in msg


def test_keyboard_callback_data_limit_and_parsing() -> None:
    prop = _make_proposal()
    kb = build_proposal_keyboard(prop)
    buttons = [btn for row in kb.inline_keyboard for btn in row]
    assert len(buttons) == 3
    for btn in buttons:
        assert isinstance(btn.callback_data, str)
        assert len(btn.callback_data.encode("utf-8")) <= CALLBACK_DATA_MAX_BYTES

    assert parse_callback_action("appr:prop-001:tok_abc123") == (
        "appr",
        "prop-001",
        "tok_abc123",
    )
    assert parse_callback_action("rej:prop-001") == ("rej", "prop-001", None)
    assert parse_callback_action("det:prop-001") == ("det", "prop-001", None)

    long_prop = _make_proposal(proposal_id="p" * 40, approval_token="t" * 40)
    with pytest.raises(ValidationError):
        build_proposal_keyboard(long_prop)


@pytest.mark.parametrize(
    "bad_data",
    [
        "",
        "appr:prop-001:tok:250.00",
        "appr:prop-001:tok?price=100",
        "appr:prop-001:qty=99",
        "appr:prop-001:tok 10",
        "appr:prop-001",
        "rej:prop-001:tok",
        "det:prop-001:price=1",
        "buy:prop-001:tok",
        "a" * 65,
    ],
)
def test_parse_callback_action_rejects_injection_and_malformed(bad_data: str) -> None:
    with pytest.raises(ValidationError):
        parse_callback_action(bad_data)


def test_simulator_routes_commands_and_callbacks_and_blocks_live() -> None:
    calls: list[tuple[str, ...]] = []

    def _rec(reply: str, *args: str) -> str:
        calls.append(args)
        return reply

    callbacks: dict[str, Callable[..., str]] = {
        "approve": lambda pid, tok: _rec(f"approved {pid}", "approve", pid, tok),
        "reject": lambda pid: _rec(f"rejected {pid}", "reject", pid),
        "details": lambda pid: _rec(f"details {pid}", "details", pid),
        "status": lambda: _rec("mode=PAPER", "status"),
        "positions": lambda: _rec("none", "positions"),
        "halt": lambda reason: _rec(f"halted: {reason}", "halt", reason),
    }
    cfg = _make_config(webhook_secret="sec-ok")
    sim = LocalTelegramSimulator(cfg, callbacks=callbacks)
    assert sim.webhook_verified is False
    assert "bot_token" not in repr(cfg)
    assert "sec-ok" not in repr(cfg)

    msg = sim.send_proposal(_make_proposal())
    assert msg["simulated"] is True
    assert sim.sent_messages[-1]["reply_markup"] is not None

    for live_cmd in ("/live", "/enable_live", "/mode live", "/LIVE"):
        with pytest.raises(LiveTradingDisabledError, match="Telegram cannot enable live mode"):
            sim.receive_command(
                live_cmd,
                user_id=1001,
                chat_id=2002,
                webhook_secret_header="sec-ok",
            )

    assert (
        sim.receive_command("/status", user_id=1001, chat_id=2002, webhook_secret_header="sec-ok")
        == "mode=PAPER"
    )
    assert (
        sim.receive_command(
            "/positions", user_id=1001, chat_id=2002, webhook_secret_header="sec-ok"
        )
        == "none"
    )
    assert (
        sim.receive_command(
            "/halt risk breach", user_id=1001, chat_id=2002, webhook_secret_header="sec-ok"
        )
        == "halted: risk breach"
    )
    assert (
        sim.receive_command(
            "/approve prop-001 tok_abc123",
            user_id=1001,
            chat_id=2002,
            webhook_secret_header="sec-ok",
        )
        == "approved prop-001"
    )

    assert (
        sim.receive_callback(
            "cq-1",
            "appr:prop-001:tok_abc123",
            user_id=1001,
            chat_id=2002,
            webhook_secret_header="sec-ok",
        )
        == "approved prop-001"
    )
    assert (
        sim.receive_callback(
            "cq-2",
            "rej:prop-001",
            user_id=1001,
            chat_id=2002,
            webhook_secret_header="sec-ok",
        )
        == "rejected prop-001"
    )
    assert (
        sim.receive_callback(
            "cq-3",
            "det:prop-001",
            user_id=1001,
            chat_id=2002,
            webhook_secret_header="sec-ok",
        )
        == "details prop-001"
    )
    assert [a["callback_query_id"] for a in sim.answered_callbacks] == ["cq-1", "cq-2", "cq-3"]

    with pytest.raises(UnauthorizedApprovalError):
        sim.receive_command("/status", user_id=1001, chat_id=2002, webhook_secret_header="bad")
    with pytest.raises(UnauthorizedApprovalError):
        sim.receive_command("/status", user_id=1001, chat_id=2002)

    with pytest.raises(ValidationError):
        sim.receive_callback(
            "cq-bad",
            "appr:prop-001:tok?price=1",
            user_id=1001,
            chat_id=2002,
            webhook_secret_header="sec-ok",
        )
    assert sim.answered_callbacks[-1]["callback_query_id"] == "cq-bad"
    assert sim.answered_callbacks[-1]["show_alert"] is True

    assert (
        sim.receive_command(
            "/halt " + "x" * 400, user_id=1001, chat_id=2002, webhook_secret_header="sec-ok"
        )
        == f"halted: {'x' * 240}"
    )

    # Empty secret fails closed by default; explicit opt-in allows unsigned local dispatch.
    unsigned_cfg = _make_config(webhook_secret="")
    strict_sim = LocalTelegramSimulator(unsigned_cfg, callbacks=callbacks)
    with pytest.raises(UnauthorizedApprovalError):
        strict_sim.receive_command("/status", user_id=1001, chat_id=2002)
    local_sim = LocalTelegramSimulator(unsigned_cfg, callbacks=callbacks, allow_unsigned_local=True)
    assert local_sim.receive_command("/status", user_id=1001, chat_id=2002) == "mode=PAPER"
    with pytest.raises(UnauthorizedApprovalError):
        local_sim.receive_command(
            "/status", user_id=1001, chat_id=2002, webhook_secret_header="unexpected"
        )

    assert ("status",) in calls
    assert ("positions",) in calls
    assert ("halt", "risk breach") in calls
    assert ("approve", "prop-001", "tok_abc123") in calls
    assert ("reject", "prop-001") in calls
    assert ("details", "prop-001") in calls


# --- Upstox Sandbox ---


def test_upstox_sandbox_place_modify_cancel_status() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "success", "data": {"order_id": "sbx-1"}})

    cfg = UpstoxSandboxConfig(access_token="sbx-secret-xyz", algo_name="DESKPILOT_SBX")
    assert cfg.configured is True
    assert "sbx-secret-xyz" not in repr(cfg)

    with UpstoxSandboxClient(cfg, transport=httpx.MockTransport(handler)) as client:
        assert client.configured is True
        assert client.verified is False
        assert "sbx-secret-xyz" not in repr(client)

        res = client.place_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=10,
            price=Decimal("250.03"),
            tag="dp-test",
        )
        assert res["data"]["order_id"] == "sbx-1"
        client.modify_order(order_id="sbx-1", quantity=12, price=Decimal("250.09"))
        client.cancel_order("sbx-1")
        client.get_order_status("sbx-1")

    place_req, mod_req, cancel_req, status_req = seen
    assert place_req.url == httpx.URL("https://api-sandbox.upstox.com/v2/order/place")
    assert place_req.headers["Authorization"] == "Bearer sbx-secret-xyz"
    assert place_req.headers["X-Algo-Name"] == "DESKPILOT_SBX"
    body = json.loads(place_req.content)
    assert body == {
        "quantity": 10,
        "product": "D",
        "validity": "DAY",
        "price": 250.0,
        "instrument_token": "NSE_EQ|INE002A01018",
        "order_type": "LIMIT",
        "transaction_type": "BUY",
        "disclosed_quantity": 0,
        "trigger_price": 0.0,
        "is_amo": False,
        "tag": "dp-test",
    }
    assert mod_req.method == "PUT"
    assert json.loads(mod_req.content)["price"] == 250.05
    assert cancel_req.method == "DELETE"
    assert cancel_req.url.params["order_id"] == "sbx-1"
    assert status_req.method == "GET"
    assert status_req.url.params["order_id"] == "sbx-1"


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.upstox.com/v2",
        "https://api-hft.upstox.com/v2",
        "https://sandbox.upstox.com/v2",
        "http://api-sandbox.upstox.com/v2",
        "https://api-sandbox.upstox.com.evil.com/v2",
        "https://api-sandbox.upstox.com@evil.com/v2",
        "https://api-sandbox.upstox.com/v3",
        "https://api-sandbox.upstox.com/v2evil",
        "https://api-sandbox.upstox.com/v2/../v3",
        "https://api-sandbox.upstox.com/v2/%2e%2e/v3",
        "https://api-sandbox.upstox.com/v2/%2f/order/place",
        "https://api-sandbox.upstox.com/v2\\evil",
    ],
)
def test_upstox_sandbox_rejects_non_sandbox_hosts(bad_url: str) -> None:
    cfg = UpstoxSandboxConfig(access_token="tok", base_url=bad_url)
    with pytest.raises(ValidationError):
        UpstoxSandboxClient(cfg)


def test_upstox_sandbox_unconfigured_and_secret_redaction() -> None:
    unconfigured = UpstoxSandboxClient(UpstoxSandboxConfig(access_token=""))
    assert unconfigured.configured is False
    assert unconfigured.verified is False
    with pytest.raises(ValidationError, match="DESKPILOT_UPSTOX_SANDBOX_TOKEN"):
        unconfigured.place_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=1,
            price=Decimal("100.00"),
        )

    secret = "super-secret-sbx-token"

    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"bad token {secret}")

    def boom_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with {secret}")

    cfg = UpstoxSandboxConfig(access_token=secret)
    with UpstoxSandboxClient(cfg, transport=httpx.MockTransport(err_handler)) as c1:
        with pytest.raises(DeskPilotError) as exc1:
            c1.get_order_status("sbx-1")
        assert secret not in str(exc1.value)
        assert "[REDACTED]" in str(exc1.value)

    with UpstoxSandboxClient(cfg, transport=httpx.MockTransport(boom_handler)) as c2:
        with pytest.raises(DeskPilotError) as exc2:
            c2.get_order_status("sbx-1")
        assert secret not in str(exc2.value)

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://api.upstox.com/v2/order/details"})

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"not-json {secret}")

    with (
        UpstoxSandboxClient(cfg, transport=httpx.MockTransport(redirect_handler)) as c3,
        pytest.raises(DeskPilotError, match="HTTP 302"),
    ):
        c3.get_order_status("sbx-1")

    with UpstoxSandboxClient(cfg, transport=httpx.MockTransport(bad_json_handler)) as c4:
        with pytest.raises(DeskPilotError, match="invalid JSON") as exc4:
            c4.get_order_status("sbx-1")
        assert secret not in str(exc4.value)


@pytest.mark.parametrize(
    "bad_decimal",
    [Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_non_finite_decimals_rejected(bad_decimal: Decimal) -> None:
    cfg = UpstoxSandboxConfig(access_token="tok")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))
    with UpstoxSandboxClient(cfg, transport=transport) as client:
        with pytest.raises(ValidationError):
            client.place_order(
                instrument_token="NSE_EQ|INE002A01018",
                side=Side.BUY,
                quantity=1,
                price=bad_decimal,
            )
        with pytest.raises(ValidationError):
            client.modify_order(order_id="sbx-1", quantity=1, price=bad_decimal)

    with pytest.raises(PydanticValidationError):
        _all_open_gates(max_order_value_inr=bad_decimal)
    # Bypass model validation to prove the adapter's own cap check also holds.
    unsafe_gates = _all_open_gates().model_copy(update={"max_order_value_inr": bad_decimal})
    bad_cap_adapter = LiveDisabledAdapter(unsafe_gates)
    with pytest.raises(LiveTradingDisabledError):
        bad_cap_adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=1,
            price=Decimal("100.00"),
            transport=transport,
            allow_mocked_transport_test_only=True,
        )

    adapter = LiveDisabledAdapter(_all_open_gates())
    with pytest.raises(ValidationError):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=1,
            price=bad_decimal,
            transport=transport,
            allow_mocked_transport_test_only=True,
        )


# --- Live Disabled Adapter ---


def test_live_disabled_default_and_telegram_refusal() -> None:
    adapter = LiveDisabledAdapter()
    with pytest.raises(LiveTradingDisabledError):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=1,
            price=Decimal("100.00"),
        )
    with pytest.raises(LiveTradingDisabledError, match="Telegram cannot enable live mode"):
        adapter.enable_from_telegram()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("live_enabled", False),
        ("kill_switch_engaged", True),
        ("broker_eligible", False),
        ("sebi_nse_checks_completed", False),
        ("static_ip_registered", False),
        ("algo_name", ""),
        ("max_order_value_inr", Decimal("0")),
        ("per_order_exit_approved", False),
        ("broker_supported_exit_plan", False),
        ("endpoint_url", "http://api-hft.upstox.com/v2/order/place"),
    ],
)
def test_live_disabled_each_gate_blocks_submission(field: str, value: object) -> None:
    adapter = LiveDisabledAdapter(_all_open_gates(**{field: value}))
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))
    with pytest.raises(LiveTradingDisabledError):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=10,
            price=Decimal("100.00"),
            transport=transport,
            allow_mocked_transport_test_only=True,
        )


def test_live_disabled_blocks_cap_excess_and_real_transport_and_allows_isolated_mock() -> None:
    adapter = LiveDisabledAdapter(_all_open_gates(max_order_value_inr=Decimal("1000.00")))
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "mocked_ok"})

    mock_transport = httpx.MockTransport(handler)

    # Order value exceeds cap.
    with pytest.raises(LiveTradingDisabledError, match="exceeds cap"):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=20,
            price=Decimal("100.00"),
            transport=mock_transport,
            allow_mocked_transport_test_only=True,
        )

    # Even with all gates open, real HTTP / missing test-only flag is refused.
    with pytest.raises(LiveTradingDisabledError):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=5,
            price=Decimal("100.00"),
            transport=mock_transport,
            allow_mocked_transport_test_only=False,
        )
    with pytest.raises(LiveTradingDisabledError):
        adapter.submit_order(
            instrument_token="NSE_EQ|INE002A01018",
            side=Side.BUY,
            quantity=5,
            price=Decimal("100.00"),
            transport=httpx.HTTPTransport(),
            allow_mocked_transport_test_only=True,
        )
    assert seen == []

    # Isolated mocked transport test succeeds and verifies payload/headers.
    result = adapter.submit_order(
        instrument_token="NSE_EQ|INE002A01018",
        side=Side.BUY,
        quantity=5,
        price=Decimal("100.04"),
        access_token="mock-token",
        transport=mock_transport,
        allow_mocked_transport_test_only=True,
    )
    assert result == {"status": "mocked_ok"}
    assert len(seen) == 1
    assert seen[0].url == httpx.URL("https://api-hft.upstox.com/v2/order/place")
    assert seen[0].headers["X-Algo-Name"] == "DESKPILOT_V1"
    assert json.loads(seen[0].content)["price"] == 100.0
    assert json.loads(seen[0].content)["product"] == "D"
    assert json.loads(seen[0].content)["order_type"] == "LIMIT"


# --- Settings from the environment ---


@pytest.fixture
def integration_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr("deskpilot.cli.load_env_file", lambda: None)
    for name, value in {
        "DESKPILOT_TELEGRAM_BOT_TOKEN": "fake-bot-token",
        "DESKPILOT_TELEGRAM_WEBHOOK_SECRET": "fake-hook-secret",
        "DESKPILOT_TELEGRAM_ALLOWED_USER_ID": "1001",
        "DESKPILOT_TELEGRAM_ALLOWED_CHAT_ID": "2002",
        "DESKPILOT_UPSTOX_SANDBOX_TOKEN": "fake-sbx-token",
        "DESKPILOT_UPSTOX_ALGO_NAME": "",
    }.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_configs_load_from_env(integration_env: pytest.MonkeyPatch) -> None:
    telegram = TelegramConfig.from_env()
    assert telegram is not None
    assert telegram.bot_token == "fake-bot-token"
    assert telegram.webhook_secret == "fake-hook-secret"
    assert (telegram.allowed_user_id, telegram.allowed_chat_id) == (1001, 2002)
    upstox = UpstoxSandboxConfig.from_env()
    assert upstox.access_token == "fake-sbx-token"
    assert upstox.algo_name is None

    integration_env.setenv("DESKPILOT_TELEGRAM_BOT_TOKEN", "")
    integration_env.setenv("DESKPILOT_UPSTOX_SANDBOX_TOKEN", "")
    assert TelegramConfig.from_env() is None
    assert UpstoxSandboxConfig.from_env().configured is False


@pytest.mark.parametrize("bad_id", ["", "0", "abc"])
def test_telegram_env_requires_allowlist_ids(
    integration_env: pytest.MonkeyPatch, bad_id: str
) -> None:
    integration_env.setenv("DESKPILOT_TELEGRAM_ALLOWED_USER_ID", bad_id)
    with pytest.raises(ValidationError, match="DESKPILOT_TELEGRAM_ALLOWED_USER_ID"):
        TelegramConfig.from_env()
    assert main(["integrations"]) == 1


def test_integrations_command_hides_secrets(
    integration_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["integrations"]) == 0
    out = capsys.readouterr().out
    assert "Telegram: configured" in out
    assert "Upstox sandbox: configured" in out
    assert "fake-" not in out
