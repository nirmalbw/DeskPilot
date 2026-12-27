"""Broker adapter protocol and deterministic thread-safe PaperBroker."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from pydantic import Field

from deskpilot.contracts import (
    ZERO,
    FrozenModel,
    LiveTradingDisabledError,
    OrderState,
    Side,
    TradingMode,
    round_paise,
    utc_now,
)


class BrokerOrderRequest(FrozenModel):
    client_order_id: str
    account_id: str
    symbol: str
    side: Side
    quantity: int
    price_cap: Decimal
    stop_price: Decimal
    estimated_fees: Decimal = ZERO
    mode: TradingMode = TradingMode.PAPER


class BrokerFill(FrozenModel):
    broker_fill_id: str
    quantity: int
    fill_price: Decimal
    fees: Decimal = ZERO
    filled_at_utc: datetime


class BrokerOrderResponse(FrozenModel):
    broker_order_id: str
    client_order_id: str
    status: OrderState
    filled_qty: int = 0
    avg_fill_price: Decimal | None = None
    total_fees: Decimal = ZERO
    fills: list[BrokerFill] = Field(default_factory=list)
    reason: str = ""


class BrokerAdapter(Protocol):
    def submit_order(self, req: BrokerOrderRequest) -> BrokerOrderResponse: ...

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderResponse | None: ...

    def cancel_order(self, broker_order_id: str) -> BrokerOrderResponse: ...


class PaperBroker:
    """Deterministic offline broker with fault-injection flags for recovery tests."""

    def __init__(
        self,
        *,
        fill_price_override: Decimal | None = None,
        partial_fill_qty: int | None = None,
        simulate_timeout_after_accept: bool = False,
        simulate_reject_reason: str | None = None,
        simulate_lost_lookup: bool = False,
        charge_estimated_fees: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self.orders: dict[str, BrokerOrderResponse] = {}
        self._by_client_id: dict[str, str] = {}
        self._req_qty: dict[str, int] = {}
        self.fill_price_override = fill_price_override
        self.partial_fill_qty = partial_fill_qty
        self.simulate_timeout_after_accept = simulate_timeout_after_accept
        self.simulate_reject_reason = simulate_reject_reason
        self.simulate_lost_lookup = simulate_lost_lookup
        # ponytail: defaults to ZERO fees so demo ledger matches exact qty * fill_price check;
        # pass charge_estimated_fees=True to simulate entry fees from SizingResult.
        self.charge_estimated_fees = charge_estimated_fees

    def submit_order(self, req: BrokerOrderRequest) -> BrokerOrderResponse:
        if req.mode == TradingMode.LIVE_DISABLED:
            raise LiveTradingDisabledError("Real-money execution is disabled.")
        with self._lock:
            existing_id = self._by_client_id.get(req.client_order_id)
            if existing_id is not None:
                return self.orders[existing_id]

            broker_order_id = f"paper-{len(self.orders) + 1:06d}"
            self._req_qty[broker_order_id] = req.quantity

            if self.simulate_reject_reason is not None:
                resp = BrokerOrderResponse(
                    broker_order_id=broker_order_id,
                    client_order_id=req.client_order_id,
                    status=OrderState.REJECTED,
                    reason=self.simulate_reject_reason,
                )
            else:
                fill_price = round_paise(
                    self.fill_price_override
                    if self.fill_price_override is not None
                    else req.price_cap
                )
                qty = (
                    req.quantity
                    if self.partial_fill_qty is None
                    else min(req.quantity, max(0, self.partial_fill_qty))
                )
                fees = ZERO
                if self.charge_estimated_fees and req.estimated_fees > ZERO and req.quantity > 0:
                    fees = round_paise(req.estimated_fees * Decimal(qty) / Decimal(req.quantity))
                fills = (
                    [
                        BrokerFill(
                            broker_fill_id=f"{broker_order_id}-f1",
                            quantity=qty,
                            fill_price=fill_price,
                            fees=fees,
                            filled_at_utc=utc_now(),
                        )
                    ]
                    if qty > 0
                    else []
                )
                if qty == req.quantity:
                    status = OrderState.FILLED
                elif qty > 0:
                    status = OrderState.PARTIAL_FILL
                else:
                    status = OrderState.SUBMITTED
                resp = BrokerOrderResponse(
                    broker_order_id=broker_order_id,
                    client_order_id=req.client_order_id,
                    status=status,
                    filled_qty=qty,
                    avg_fill_price=fill_price if qty > 0 else None,
                    total_fees=fees,
                    fills=fills,
                )

            self.orders[broker_order_id] = resp
            self._by_client_id[req.client_order_id] = broker_order_id
            if self.simulate_timeout_after_accept:
                raise TimeoutError("Simulated broker timeout after order acceptance.")
            return resp

    def complete_order(
        self,
        broker_order_id: str,
        *,
        fill_price: Decimal | None = None,
        fees: Decimal = ZERO,
    ) -> BrokerOrderResponse:
        """Fill remaining quantity on an open paper order (for partial-fill tests)."""
        with self._lock:
            if broker_order_id not in self.orders:
                raise KeyError(f"Unknown broker_order_id: {broker_order_id}")
            current = self.orders[broker_order_id]
            remaining = self._req_qty[broker_order_id] - current.filled_qty
            if remaining <= 0 or current.status in (
                OrderState.FILLED,
                OrderState.CANCELLED,
                OrderState.REJECTED,
            ):
                return current
            price = round_paise(
                fill_price
                if fill_price is not None
                else (current.avg_fill_price or self.fill_price_override or ZERO)
            )
            new_fill = BrokerFill(
                broker_fill_id=f"{broker_order_id}-f{len(current.fills) + 1}",
                quantity=remaining,
                fill_price=price,
                fees=round_paise(fees),
                filled_at_utc=utc_now(),
            )
            fills = [*current.fills, new_fill]
            total_qty = sum(f.quantity for f in fills)
            total_value = sum((Decimal(f.quantity) * f.fill_price for f in fills), ZERO)
            total_fees = round_paise(sum((f.fees for f in fills), ZERO))
            updated = current.model_copy(
                update={
                    "status": OrderState.FILLED,
                    "filled_qty": total_qty,
                    "avg_fill_price": round_paise(total_value / Decimal(total_qty)),
                    "total_fees": total_fees,
                    "fills": fills,
                }
            )
            self.orders[broker_order_id] = updated
            return updated

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderResponse | None:
        with self._lock:
            if self.simulate_lost_lookup:
                return None
            broker_order_id = self._by_client_id.get(client_order_id)
            return None if broker_order_id is None else self.orders[broker_order_id]

    def cancel_order(self, broker_order_id: str) -> BrokerOrderResponse:
        with self._lock:
            if broker_order_id not in self.orders:
                raise KeyError(f"Unknown broker_order_id: {broker_order_id}")
            current = self.orders[broker_order_id]
            if current.status in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED):
                return current
            updated = current.model_copy(
                update={"status": OrderState.CANCELLED, "reason": "Cancelled by operator"}
            )
            self.orders[broker_order_id] = updated
            return updated

    def save_state(self, path: str | Path) -> None:
        """Persist paper broker orders to JSON for cross-restart reconciliation."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            payload = {
                "orders": {oid: resp.model_dump(mode="json") for oid, resp in self.orders.items()},
                "by_client_id": dict(self._by_client_id),
                "req_qty": dict(self._req_qty),
            }
        tmp = target.with_suffix(f"{target.suffix}.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(target)

    def load_state(self, path: str | Path) -> None:
        """Load persisted paper broker orders from JSON if the file exists."""
        target = Path(path)
        if not target.exists():
            return
        raw = json.loads(target.read_text(encoding="utf-8"))
        with self._lock:
            self.orders = {
                oid: BrokerOrderResponse.model_validate(data)
                for oid, data in raw.get("orders", {}).items()
            }
            self._by_client_id = {str(k): str(v) for k, v in raw.get("by_client_id", {}).items()}
            self._req_qty = {str(k): int(v) for k, v in raw.get("req_qty", {}).items()}
