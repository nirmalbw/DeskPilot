"""BrokerAdapter that routes DeskPilot orders to MegaBull's virtual-money account."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from deskpilot.contracts import (
    DeskPilotError,
    LiveTradingDisabledError,
    OrderState,
    Side,
    TradingMode,
    round_paise,
    utc_now,
)
from deskpilot.db.models import OrderIntentRow
from deskpilot.execution.broker import BrokerFill, BrokerOrderRequest, BrokerOrderResponse
from deskpilot.execution.megabull import MegaBullClient, MegaBullRejectedError
from deskpilot.math.fees import estimate_order_fees

_STATES = {
    "PENDING": OrderState.SUBMITTED,
    "COMPLETE": OrderState.FILLED,
    "CANCELLED": OrderState.CANCELLED,
}


class MegaBullBroker:
    """MegaBull has no client order ids, so lookups use the order id saved in our database.

    If a submission's outcome is unknown, lookup returns None and the worker freezes the order
    for manual review instead of risking a duplicate.
    """

    def __init__(self, client: MegaBullClient, session_factory: sessionmaker[Session]) -> None:
        self.client = client
        self._sf = session_factory

    def submit_order(self, req: BrokerOrderRequest) -> BrokerOrderResponse:
        if req.mode != TradingMode.PAPER:
            raise LiveTradingDisabledError("MegaBull orders are paper-only.")
        try:
            token = self.client.resolve(req.symbol)
        except DeskPilotError as exc:
            return self._rejected(req.client_order_id, str(exc))
        try:
            order = self.client.place_order(
                symbol=token,
                side=req.side,
                quantity=req.quantity,
                limit_price=req.price_cap if req.side is Side.BUY else None,
            )
        except MegaBullRejectedError as exc:
            return self._rejected(req.client_order_id, str(exc))
        return self._response(order, req.client_order_id, req.side, req.quantity)

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderResponse | None:
        with self._sf() as session:
            intent = session.scalars(
                select(OrderIntentRow).where(OrderIntentRow.client_order_id == client_order_id)
            ).one_or_none()
        if intent is None or not intent.broker_order_id:
            return None
        for order in self.client.orders():
            if str(order.get("id")) == intent.broker_order_id:
                return self._response(order, client_order_id, Side(intent.side), intent.quantity)
        return None

    def cancel_order(self, broker_order_id: str) -> BrokerOrderResponse:
        self.client.cancel_order(int(broker_order_id))
        return BrokerOrderResponse(
            broker_order_id=broker_order_id,
            client_order_id="",
            status=OrderState.CANCELLED,
            reason="Cancelled by DeskPilot",
        )

    @staticmethod
    def _rejected(client_order_id: str, reason: str) -> BrokerOrderResponse:
        return BrokerOrderResponse(
            broker_order_id="",
            client_order_id=client_order_id,
            status=OrderState.REJECTED,
            reason=reason,
        )

    @staticmethod
    def _response(
        order: dict[str, Any], client_order_id: str, side: Side, quantity: int
    ) -> BrokerOrderResponse:
        order_id = str(order.get("id") or "")
        status = _STATES.get(str(order.get("status")))
        if not order_id or status is None:
            raise DeskPilotError("MegaBull returned an order without a usable id or status.")
        if status is not OrderState.FILLED:
            return BrokerOrderResponse(
                broker_order_id=order_id, client_order_id=client_order_id, status=status
            )
        if order.get("qty", quantity) != quantity:
            raise DeskPilotError("MegaBull reported a different filled quantity.")
        price = round_paise(Decimal(str(order.get("price") or 0)))
        fees = estimate_order_fees(side, quantity, price)
        return BrokerOrderResponse(
            broker_order_id=order_id,
            client_order_id=client_order_id,
            status=status,
            filled_qty=quantity,
            avg_fill_price=price,
            total_fees=fees,
            fills=[
                BrokerFill(
                    broker_fill_id=f"mb-{order_id}",
                    quantity=quantity,
                    fill_price=price,
                    fees=fees,
                    filled_at_utc=utc_now(),
                )
            ],
        )
