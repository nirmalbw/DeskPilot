"""MegaBull client: live NSE/BSE prices and virtual-money orders (never real money).

API reference: https://megabull.in/paper-trading-api-india.html
"""

from __future__ import annotations

import csv
import io
import json
import os
import time
from decimal import Decimal
from types import TracebackType
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from deskpilot.contracts import DeskPilotError, FrozenModel, Side, ValidationError
from deskpilot.execution.upstox_sandbox import redact_secret, require_positive_finite

GET_RETRY_DELAYS_S = (1.0, 3.0)
BASE_URL = "https://api.megabull.in"
API_KEY_ENV = "DESKPILOT_MEGABULL_API_KEY"
MAX_ORDER_QTY = 10_000


class MegaBullRejectedError(DeskPilotError):
    """MegaBull refused the request, so no order was created."""


class MegaBullConfig(FrozenModel):
    api_key: str = Field(default="", repr=False)
    timeout_s: float = 15.0

    @property
    def configured(self) -> bool:
        return bool(self.api_key.strip())

    @classmethod
    def from_env(cls) -> MegaBullConfig:
        return cls(api_key=os.getenv(API_KEY_ENV, "").strip())


class Instrument(FrozenModel):
    symbol: str
    name: str
    token: str


class Quote(FrozenModel):
    token: str
    name: str
    exchange: str
    price: Decimal


def _is_instrument_file_url(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (
        parts.scheme == "https"
        and host.startswith("megabull-open.s3.")
        and host.endswith(".amazonaws.com")
    )


class MegaBullClient:
    """Synchronous client pinned to MegaBull's paper-trading host."""

    def __init__(
        self, config: MegaBullConfig, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        if not config.configured:
            raise ValidationError(f"MegaBull is not configured: set {API_KEY_ENV} in .env.")
        self._key = config.api_key
        # The key is added per API request so it is never sent to the instrument file host.
        self._client = httpx.Client(
            timeout=config.timeout_s, transport=transport, follow_redirects=False
        )
        self._instruments: list[Instrument] | None = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> MegaBullClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _request(self, method: str, path: str, *, body: Any = None) -> Any:
        try:
            for delay in (*(GET_RETRY_DELAYS_S if method == "GET" else ()), None):
                try:
                    response = self._client.request(
                        method, f"{BASE_URL}{path}", headers={"api-key": self._key}, json=body
                    )
                    break
                except httpx.TransportError:
                    # Only reads are retried, so a dropped connection cannot repeat an order.
                    if delay is None:
                        raise
                    time.sleep(delay)
        except httpx.HTTPError as exc:
            detail = redact_secret(str(exc), self._key)
            hint = "" if method == "GET" else " It may still have gone through: check your orders."
            raise DeskPilotError(f"MegaBull request failed: {detail}.{hint}") from None
        try:
            data = json.loads(response.text, parse_float=Decimal)
        except ValueError:
            data = None
        if response.status_code != 200:
            messages = data.get("message") if isinstance(data, dict) else None
            detail = "; ".join(map(str, messages)) if isinstance(messages, list) else "no details"
            if response.status_code == 401:
                detail += f". Generate a new key in your MegaBull profile and update {API_KEY_ENV}"
            refused = 400 <= response.status_code < 500 and response.status_code != 408
            raise (MegaBullRejectedError if refused else DeskPilotError)(
                f"MegaBull returned HTTP {response.status_code}: "
                f"{redact_secret(detail, self._key)[:300]}"
            )
        if data is None:
            raise DeskPilotError("MegaBull returned invalid JSON.")
        return data

    def _get_dict(self, path: str) -> dict[str, Any]:
        data = self._request("GET", path)
        if not isinstance(data, dict):
            raise DeskPilotError("MegaBull returned an unexpected response.")
        return data

    def _get_list(self, path: str) -> list[dict[str, Any]]:
        data = self._request("GET", path)
        if not isinstance(data, list):
            raise DeskPilotError("MegaBull returned an unexpected response.")
        return data

    def instruments(self) -> list[Instrument]:
        if self._instruments is None:
            url = str(self._get_dict("/api/marketwatch/instruments").get("downloadUrl", ""))
            if not _is_instrument_file_url(url):
                raise DeskPilotError("MegaBull returned an unexpected instrument file address.")
            try:
                response = self._client.get(url)
                response.raise_for_status()
                rows = csv.DictReader(io.StringIO(response.text))
                self._instruments = [
                    Instrument(
                        symbol=row["tradingSymbol"],
                        name=row["instrumentName"],
                        token=row["instrumentToken"],
                    )
                    for row in rows
                ]
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                raise DeskPilotError(
                    f"Could not load MegaBull instruments ({type(exc).__name__})."
                ) from None
        return self._instruments

    def resolve(self, symbol: str) -> str:
        """Return the instrument token for an exact trading symbol, or a numeric token as is."""
        wanted = symbol.strip().upper()
        if wanted.isascii() and wanted.isdigit():
            return wanted
        tokens = sorted({i.token for i in self.instruments() if i.symbol.strip().upper() == wanted})
        if not tokens:
            raise ValidationError(f"Unknown MegaBull symbol: {symbol}")
        if len(tokens) > 1:
            raise ValidationError(
                f"{symbol} matches several instruments; use a token instead: {', '.join(tokens)}"
            )
        if not (tokens[0].isascii() and tokens[0].isdigit()):
            raise DeskPilotError("MegaBull returned an invalid instrument token.")
        return tokens[0]

    def quote(self, symbol: str) -> Quote:
        token = self.resolve(symbol)
        data = self._get_dict(f"/api/marketwatch/ltp/{token}")
        raw = data.get("ltp")
        if isinstance(raw, bool) or not isinstance(raw, int | Decimal):
            raise DeskPilotError(f"MegaBull returned no price for {symbol}.")
        price = Decimal(raw)
        require_positive_finite(price, "MegaBull price")
        if str(data.get("instrumentToken", token)) != token:
            raise DeskPilotError("MegaBull returned a price for a different instrument.")
        return Quote(
            token=token,
            name=str(data.get("displayName") or symbol),
            exchange=str(data.get("exchange") or ""),
            price=price,
        )

    def account(self) -> dict[str, Any]:
        """Virtual balances only; the profile's personal details are dropped."""
        data = self._get_dict("/api/user/my")
        return {
            key: data.get(key)
            for key in ("virtualMoney", "virtualMoneyBlocked", "virtualMoneyLeft")
        }

    def orders(self) -> list[dict[str, Any]]:
        data = self._get_dict("/api/order/my")
        return [*(data.get("open") or []), *(data.get("executed") or [])]

    def positions(self) -> list[dict[str, Any]]:
        return self._get_list("/api/position/my")

    def holdings(self) -> list[dict[str, Any]]:
        return self._get_list("/api/holding/my")

    def place_order(
        self,
        *,
        symbol: str,
        side: Side,
        quantity: int,
        limit_price: Decimal | None = None,
        duration: Literal["CNC", "MIS"] = "CNC",
    ) -> dict[str, Any]:
        """Place one virtual order. Never retried, so a timeout cannot create a duplicate."""
        if isinstance(quantity, bool) or not 0 < quantity < MAX_ORDER_QTY:
            raise ValidationError(f"quantity must be between 1 and {MAX_ORDER_QTY - 1}.")
        if limit_price is not None:
            require_positive_finite(limit_price, "limit price")
        data = self._request(
            "POST",
            "/api/order/buysell",
            body={
                "instrumentToken": self.resolve(symbol),
                "qty": quantity,
                "type": side.value,
                "duration": duration,
                "orderType": "MKT" if limit_price is None else "LIMIT",
                "price": 0 if limit_price is None else float(limit_price),
            },
        )
        if not isinstance(data, dict):
            raise DeskPilotError("Unexpected order response from MegaBull: check your orders.")
        return data

    def cancel_order(self, order_id: int) -> None:
        data = self._request("PUT", "/api/order/bulk/cancel", body=[order_id])
        result = data[0] if isinstance(data, list) and data else None
        if not isinstance(result, dict) or result.get("status") != "SUCCESS":
            reason = result.get("msg") if isinstance(result, dict) else None
            raise DeskPilotError(f"Order {order_id} was not cancelled: {reason or 'no details'}")
