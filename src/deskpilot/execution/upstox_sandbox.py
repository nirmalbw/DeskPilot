"""Upstox Sandbox v2 HTTP client (sandbox-only, NSE delivery LIMIT orders)."""

from __future__ import annotations

import os
from decimal import Decimal
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from deskpilot.contracts import DeskPilotError, FrozenModel, Side, ValidationError, floor_tick

SANDBOX_HOST = "api-sandbox.upstox.com"
DEFAULT_SANDBOX_BASE_URL = "https://api-sandbox.upstox.com/v2"
UNCONFIGURED_SANDBOX_MSG = (
    "Upstox sandbox client is unconfigured: missing DESKPILOT_UPSTOX_SANDBOX_TOKEN "
    "(sandbox connectivity is unverified)."
)


def _assert_sandbox_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path
    path_lower = path.lower()
    if (
        parts.scheme != "https"
        or parts.hostname != SANDBOX_HOST
        or parts.port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or not (path == "/v2" or path.startswith("/v2/"))
        or ".." in path_lower
        or "\\" in path_lower
        or "%2e" in path_lower
        or "%2f" in path_lower
        or "%5c" in path_lower
    ):
        raise ValidationError(
            "Upstox sandbox URL must target https://api-sandbox.upstox.com/v2; "
            "non-sandbox hosts refused."
        )
    return url.rstrip("/")


def require_positive_finite(value: Decimal, label: str) -> None:
    if not value.is_finite() or value <= 0:
        raise ValidationError(f"{label} must be finite and positive.")


def redact_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[REDACTED]")
    return text


def build_nse_delivery_payload(
    *,
    instrument_token: str,
    side: Side,
    quantity: int,
    price: Decimal,
    tag: str | None = None,
) -> dict[str, Any]:
    """Build a strict NSE delivery DAY LIMIT order payload with tick-floored price."""
    token = instrument_token.strip()
    if not token:
        raise ValidationError("instrument_token must be non-empty.")
    if isinstance(quantity, bool) or quantity <= 0:
        raise ValidationError("quantity must be a positive integer.")
    require_positive_finite(price, "price")
    floored = floor_tick(price)
    if floored <= 0:
        raise ValidationError("Tick-floored price must be positive.")
    payload: dict[str, Any] = {
        "quantity": int(quantity),
        "product": "D",
        "validity": "DAY",
        "price": float(floored),
        "instrument_token": token,
        "order_type": "LIMIT",
        "transaction_type": side.value,
        "disclosed_quantity": 0,
        "trigger_price": 0.0,
        "is_amo": False,
    }
    if tag is not None:
        payload["tag"] = tag
    return payload


class UpstoxSandboxConfig(FrozenModel):
    access_token: str = Field(default="", repr=False)
    base_url: str = DEFAULT_SANDBOX_BASE_URL
    algo_name: str | None = None
    timeout_s: float = 10.0

    @property
    def configured(self) -> bool:
        return bool(self.access_token.strip())

    @classmethod
    def from_env(cls) -> UpstoxSandboxConfig:
        """Build from DESKPILOT_UPSTOX_* variables; a blank token stays unconfigured."""
        return cls(
            access_token=os.getenv("DESKPILOT_UPSTOX_SANDBOX_TOKEN", "").strip(),
            algo_name=os.getenv("DESKPILOT_UPSTOX_ALGO_NAME", "").strip() or None,
        )


# ponytail: synchronous httpx.Client only; add async client if worker adopts asyncio later.
class UpstoxSandboxClient:
    """Thin Upstox Sandbox v2 client with strict host pinning and secret redaction."""

    def __init__(
        self,
        config: UpstoxSandboxConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.base_url = _assert_sandbox_url(config.base_url)
        self.configured = config.configured
        # Sandbox connectivity is unverified without DESKPILOT_UPSTOX_SANDBOX_TOKEN.
        self.verified = False
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=config.timeout_s,
            transport=transport,
            follow_redirects=False,
        )

    def __repr__(self) -> str:
        return (
            f"UpstoxSandboxClient(base_url={self.base_url!r}, "
            f"configured={self.configured!r}, algo_name={self.config.algo_name!r})"
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> UpstoxSandboxClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        if not self.configured:
            raise ValidationError(UNCONFIGURED_SANDBOX_MSG)
        headers = {
            "Authorization": f"Bearer {self.config.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.config.algo_name and self.config.algo_name.strip():
            headers["X-Algo-Name"] = self.config.algo_name.strip()
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = self._headers()
        url = _assert_sandbox_url(f"{self.base_url}{path}")
        secret = self.config.access_token
        try:
            response = self._client.request(
                method,
                url,
                headers=headers,
                json=json,
                params=params,
            )
        except httpx.HTTPError as exc:
            raise DeskPilotError(
                f"Upstox sandbox request failed: {redact_secret(str(exc), secret)}"
            ) from None

        if response.status_code >= 300:
            body = redact_secret(response.text, secret)
            raise DeskPilotError(
                f"Upstox sandbox returned HTTP {response.status_code}: {body[:300]}"
            )
        try:
            data: Any = response.json()
        except ValueError as exc:
            raise DeskPilotError(
                f"Upstox sandbox returned invalid JSON: {redact_secret(str(exc), secret)}"
            ) from None
        if not isinstance(data, dict):
            raise DeskPilotError("Upstox sandbox returned non-object JSON response.")
        return data

    def place_order(
        self,
        *,
        instrument_token: str,
        side: Side,
        quantity: int,
        price: Decimal,
        tag: str | None = None,
    ) -> dict[str, Any]:
        payload = build_nse_delivery_payload(
            instrument_token=instrument_token,
            side=side,
            quantity=quantity,
            price=price,
            tag=tag,
        )
        return self._request("POST", "/order/place", json=payload)

    def modify_order(
        self,
        *,
        order_id: str,
        quantity: int,
        price: Decimal,
    ) -> dict[str, Any]:
        clean_id = order_id.strip()
        if not clean_id:
            raise ValidationError("order_id must be non-empty.")
        if isinstance(quantity, bool) or quantity <= 0:
            raise ValidationError("quantity must be a positive integer.")
        require_positive_finite(price, "price")
        payload: dict[str, Any] = {
            "order_id": clean_id,
            "order_type": "LIMIT",
            "validity": "DAY",
            "quantity": int(quantity),
            "price": float(floor_tick(price)),
            "disclosed_quantity": 0,
            "trigger_price": 0.0,
        }
        return self._request("PUT", "/order/modify", json=payload)

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        clean_id = order_id.strip()
        if not clean_id:
            raise ValidationError("order_id must be non-empty.")
        return self._request("DELETE", "/order/cancel", params={"order_id": clean_id})

    def get_order_status(self, order_id: str) -> dict[str, Any]:
        clean_id = order_id.strip()
        if not clean_id:
            raise ValidationError("order_id must be non-empty.")
        return self._request("GET", "/order/details", params={"order_id": clean_id})
