"""Execution layer: broker adapter, atomic approval state machine, and outbox worker."""

from deskpilot.execution.approval import (
    ApprovalResult,
    approve_proposal,
    create_proposal,
    get_available_cash,
    is_halted,
    reject_proposal,
    set_halt,
)
from deskpilot.execution.broker import (
    BrokerAdapter,
    BrokerFill,
    BrokerOrderRequest,
    BrokerOrderResponse,
    PaperBroker,
)
from deskpilot.execution.worker import process_outbox_once

__all__ = [
    "ApprovalResult",
    "BrokerAdapter",
    "BrokerFill",
    "BrokerOrderRequest",
    "BrokerOrderResponse",
    "PaperBroker",
    "approve_proposal",
    "create_proposal",
    "get_available_cash",
    "is_halted",
    "process_outbox_once",
    "reject_proposal",
    "set_halt",
]
