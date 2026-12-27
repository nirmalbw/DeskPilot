"""Hard-disabled live execution adapter enforcing SEBI/NSE compliance gates."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, NoReturn
from urllib.parse import urlsplit

import httpx

from deskpilot.contracts import (
    FrozenModel,
    LiveTradingDisabledError,
    Side,
    ValidationError,
    floor_tick,
)
from deskpilot.execution.upstox_sandbox import (
    build_nse_delivery_payload,
    redact_secret,
    require_positive_finite,
)


class LiveComplianceGates(FrozenModel):
    live_enabled: bool = False
    kill_switch_engaged: bool = True
    broker_eligible: bool = False
    sebi_nse_checks_completed: bool = False
    static_ip_registered: bool = False
    algo_name: str = ""
    max_order_value_inr: Decimal = Decimal("0")
    per_order_exit_approved: bool = False
    broker_supported_exit_plan: bool = False
    endpoint_url: str = "https://api-hft.upstox.com/v2/order/place"


class LiveDisabledAdapter:
    """Safety wrapper that blocks real-money execution unless all gates pass in mock tests."""

    def __init__(self, gates: LiveComplianceGates | None = None) -> None:
        self.gates = gates or LiveComplianceGates()

    def check_gates(self, *, order_value_inr: Decimal | None = None) -> None:
        g = self.gates
        if not g.live_enabled:
            raise LiveTradingDisabledError("Live trading is disabled (live_enabled=False).")
        if g.kill_switch_engaged:
            raise LiveTradingDisabledError("Kill switch is engaged.")
        if not g.broker_eligible:
            raise LiveTradingDisabledError("Broker account is not eligible for live API trading.")
        if not g.sebi_nse_checks_completed:
            raise LiveTradingDisabledError("SEBI/NSE Apr 2026 compliance checks are not completed.")
        if not g.static_ip_registered:
            raise LiveTradingDisabledError("Static IP is not registered/whitelisted.")
        if not g.algo_name.strip():
            raise LiveTradingDisabledError("Missing required X-Algo-Name header value.")
        if not g.max_order_value_inr.is_finite() or g.max_order_value_inr <= 0:
            raise LiveTradingDisabledError(
                "Hard monetary cap (max_order_value_inr) must be finite and > 0."
            )
        if order_value_inr is not None and (
            not order_value_inr.is_finite() or order_value_inr > g.max_order_value_inr
        ):
            raise LiveTradingDisabledError(
                f"Order value INR {order_value_inr} exceeds cap INR {g.max_order_value_inr}."
            )
        if not g.per_order_exit_approved:
            raise LiveTradingDisabledError(
                "Per-order approval of exact exit instructions is required."
            )
        if not g.broker_supported_exit_plan:
            raise LiveTradingDisabledError(
                "Broker-supported exit plan required; unattended live exits are blocked."
            )
        parts = urlsplit(g.endpoint_url)
        if parts.scheme != "https" or not parts.hostname:
            raise LiveTradingDisabledError("Live endpoint_url must be a valid HTTPS URL.")

    def submit_order(
        self,
        *,
        instrument_token: str,
        side: Side,
        quantity: int,
        price: Decimal,
        access_token: str = "",
        transport: httpx.BaseTransport | None = None,
        allow_mocked_transport_test_only: bool = False,
    ) -> dict[str, Any]:
        """Always refuses real HTTP calls; permits isolated mocked-transport tests only."""
        self.check_gates()
        if isinstance(quantity, bool) or quantity <= 0:
            raise ValidationError("quantity must be a positive integer.")
        require_positive_finite(price, "price")
        order_value = floor_tick(price) * quantity
        if order_value > self.gates.max_order_value_inr:
            raise LiveTradingDisabledError(
                f"Order value INR {order_value} exceeds cap INR {self.gates.max_order_value_inr}."
            )
        if not allow_mocked_transport_test_only or not isinstance(transport, httpx.MockTransport):
            raise LiveTradingDisabledError(
                "Real-money execution is hard-disabled; only httpx.MockTransport tests allowed."
            )

        payload = build_nse_delivery_payload(
            instrument_token=instrument_token,
            side=side,
            quantity=quantity,
            price=price,
        )
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Algo-Name": self.gates.algo_name.strip(),
        }
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"

        try:
            with httpx.Client(transport=transport, follow_redirects=False) as client:
                response = client.post(self.gates.endpoint_url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LiveTradingDisabledError(
                f"Mocked live request failed: {redact_secret(str(exc), access_token)}"
            ) from None

        if response.status_code >= 300:
            body = redact_secret(response.text, access_token)
            raise LiveTradingDisabledError(
                f"Mocked live endpoint returned HTTP {response.status_code}: {body[:300]}"
            )
        try:
            data: Any = response.json()
        except ValueError as exc:
            detail = redact_secret(str(exc), access_token)
            raise LiveTradingDisabledError(
                f"Mocked live endpoint returned invalid JSON: {detail}"
            ) from None
        if not isinstance(data, dict):
            raise LiveTradingDisabledError("Mocked live endpoint returned non-object JSON.")
        return data

    @staticmethod
    def enable_from_telegram() -> NoReturn:
        raise LiveTradingDisabledError("Telegram cannot enable live mode.")
