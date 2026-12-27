"""Telegram approval interface and offline simulator (no live orders or webhooks).

Live Telegram webhook delivery is unverified without ``DESKPILOT_TELEGRAM_BOT_TOKEN``.
"""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import Field, field_validator
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from deskpilot.contracts import (
    FrozenModel,
    LiveTradingDisabledError,
    ProposalSnapshot,
    UnauthorizedApprovalError,
    ValidationError,
    format_ist,
    round_paise,
)

CALLBACK_DATA_MAX_BYTES = 64
ALLOWED_CALLBACK_ACTIONS = frozenset({"appr", "rej", "det"})
UNVERIFIED_WEBHOOK_NOTE = (
    "Live Telegram webhook delivery is unverified without DESKPILOT_TELEGRAM_BOT_TOKEN."
)
_SAFE_PART_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_LIVE_REFUSAL_MSG = "Telegram cannot enable live mode."


def _env_id(name: str) -> int:
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        value = 0
    if value == 0:
        raise ValidationError(f"{name} must be a non-zero integer when the bot token is set.")
    return value


class TelegramConfig(FrozenModel):
    bot_token: str = Field(default="", repr=False)
    webhook_secret: str = Field(default="", repr=False)
    allowed_user_id: int
    allowed_chat_id: int
    private_chat_only: bool = True

    @field_validator("allowed_user_id", "allowed_chat_id")
    @classmethod
    def _reject_zero_id(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Telegram user_id and chat_id must be non-zero.")
        return value

    @property
    def configured(self) -> bool:
        return bool(self.bot_token.strip())

    @classmethod
    def from_env(cls) -> TelegramConfig | None:
        """Build from DESKPILOT_TELEGRAM_* variables; None when no bot token is set."""
        token = os.getenv("DESKPILOT_TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            return None
        return cls(
            bot_token=token,
            webhook_secret=os.getenv("DESKPILOT_TELEGRAM_WEBHOOK_SECRET", "").strip(),
            allowed_user_id=_env_id("DESKPILOT_TELEGRAM_ALLOWED_USER_ID"),
            allowed_chat_id=_env_id("DESKPILOT_TELEGRAM_ALLOWED_CHAT_ID"),
        )


def verify_webhook_secret(header_value: str | None, expected_secret: str) -> bool:
    """Constant-time webhook secret check; fails closed when expected secret is empty."""
    if not expected_secret or not expected_secret.strip() or not header_value:
        return False
    return hmac.compare_digest(header_value.encode("utf-8"), expected_secret.encode("utf-8"))


def authorize_sender(
    user_id: int,
    chat_id: int,
    chat_type: str,
    config: TelegramConfig,
) -> None:
    """Allow only the configured user/chat (and private chats when enforced)."""
    if user_id != config.allowed_user_id:
        raise UnauthorizedApprovalError("Sender user_id is not authorized.")
    if chat_id != config.allowed_chat_id:
        raise UnauthorizedApprovalError("Sender chat_id is not authorized.")
    if config.private_chat_only and chat_type != "private":
        raise UnauthorizedApprovalError("Only private Telegram chats are authorized.")


def format_proposal_message(prop: ProposalSnapshot) -> str:
    """Render a proposal snapshot with IST timestamps and full risk context."""
    lines: list[str] = []
    if prop.is_simulated:
        lines.append("[SIMULATED - NO LIVE ORDERS]")
    lines.extend(
        [
            f"Proposal: {prop.proposal_id}",
            f"Mode: {prop.mode.value} | Variant: {prop.variant.value}",
            f"Action: {prop.side.value} {prop.quantity} x {prop.symbol} ({prop.masked_symbol})",
            (
                f"Price cap: INR {round_paise(prop.price_cap)} | "
                f"Stop: INR {round_paise(prop.stop_price)}"
            ),
            f"Cash required: INR {round_paise(prop.cash_required)}",
            f"Estimated fees: INR {round_paise(prop.estimated_fees)}",
            f"Planned loss: INR {round_paise(prop.planned_loss)}",
            (
                f"Gap scenario: INR {round_paise(prop.gap_price)} -> "
                f"INR {round_paise(prop.gap_loss)}"
            ),
            f"Holding period: {prop.holding_sessions} sessions",
            f"Exit policy: {prop.exit_policy}",
            f"Evidence IDs: {', '.join(prop.evidence_ids) if prop.evidence_ids else 'none'}",
            f"Disagreement: {prop.disagreement_note or 'none'}",
            f"Expires: {format_ist(prop.expires_at_utc)}",
        ]
    )
    return "\n".join(lines)


def _checked_callback_data(data: str) -> str:
    if len(data.encode("utf-8")) > CALLBACK_DATA_MAX_BYTES:
        raise ValidationError(f"Telegram callback_data exceeds {CALLBACK_DATA_MAX_BYTES} bytes.")
    return data


def _validate_safe_part(value: str, label: str) -> str:
    if not value or not _SAFE_PART_RE.fullmatch(value):
        raise ValidationError(f"Invalid {label} in Telegram payload.")
    return value


def build_proposal_keyboard(prop: ProposalSnapshot) -> InlineKeyboardMarkup:
    """Build Approve / Reject / Details inline keyboard within Telegram's 64-byte limit."""
    proposal_id = _validate_safe_part(prop.proposal_id, "proposal_id")
    token = _validate_safe_part(prop.approval_token, "approval_token")
    approve_data = _checked_callback_data(f"appr:{proposal_id}:{token}")
    reject_data = _checked_callback_data(f"rej:{proposal_id}")
    details_data = _checked_callback_data(f"det:{proposal_id}")
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(text="Approve", callback_data=approve_data),
                InlineKeyboardButton(text="Reject", callback_data=reject_data),
            ],
            [InlineKeyboardButton(text="Details", callback_data=details_data)],
        ]
    )


def parse_callback_action(data: str) -> tuple[str, str, str | None]:
    """Strictly parse whitelisted callback payloads; reject overrides or malformed input."""
    if not data or len(data.encode("utf-8")) > CALLBACK_DATA_MAX_BYTES:
        raise ValidationError("Callback payload is empty or exceeds 64 bytes.")
    parts = data.split(":")
    action = parts[0]
    if action not in ALLOWED_CALLBACK_ACTIONS:
        raise ValidationError(f"Unsupported callback action: {action!r}")
    if action == "appr":
        if len(parts) != 3:
            raise ValidationError("Approve callback must be 'appr:<proposal_id>:<token>'.")
        return (
            action,
            _validate_safe_part(parts[1], "proposal_id"),
            _validate_safe_part(parts[2], "token"),
        )
    if len(parts) != 2:
        raise ValidationError(f"Callback '{action}' must be '{action}:<proposal_id>'.")
    return (action, _validate_safe_part(parts[1], "proposal_id"), None)


def _require_callback(
    callbacks: Mapping[str, Callable[..., str]],
    name: str,
) -> Callable[..., str]:
    fn = callbacks.get(name)
    if fn is None:
        raise ValidationError(f"Callback '{name}' is not configured.")
    return fn


def handle_command(
    text: str,
    *,
    user_id: int,
    chat_id: int,
    chat_type: str,
    config: TelegramConfig,
    callbacks: Mapping[str, Callable[..., str]],
) -> str:
    """Authorize and dispatch Telegram commands without allowing live mode activation."""
    authorize_sender(user_id, chat_id, chat_type, config)
    parts = text.strip().split()
    if not parts or not parts[0].startswith("/"):
        raise ValidationError("Command must start with '/'.")
    cmd = parts[0].split("@", 1)[0].lower()
    args = parts[1:]

    if cmd in {"/live", "/enable_live"} or (cmd == "/mode" and args and args[0].lower() == "live"):
        raise LiveTradingDisabledError(_LIVE_REFUSAL_MSG)

    if cmd == "/approve":
        if len(args) != 2:
            raise ValidationError("Usage: /approve <proposal_id> <token>")
        proposal_id = _validate_safe_part(args[0], "proposal_id")
        token = _validate_safe_part(args[1], "token")
        return _require_callback(callbacks, "approve")(proposal_id, token)

    if cmd == "/status":
        if args:
            raise ValidationError("Usage: /status")
        return _require_callback(callbacks, "status")()

    if cmd == "/positions":
        if args:
            raise ValidationError("Usage: /positions")
        return _require_callback(callbacks, "positions")()

    if cmd == "/halt":
        reason = (" ".join(args).strip() or "Halted via Telegram")[:240]
        return _require_callback(callbacks, "halt")(reason)

    raise ValidationError(f"Unsupported command: {cmd}")


# ponytail: in-memory list log for offline testing; swap for PTB Application webhook in prod.
class LocalTelegramSimulator:
    """Offline Telegram simulator recording outgoing messages and callback_query.answer()."""

    def __init__(
        self,
        config: TelegramConfig,
        callbacks: Mapping[str, Callable[..., str]] | None = None,
        *,
        allow_unsigned_local: bool = False,
    ) -> None:
        self.config = config
        self.callbacks: dict[str, Callable[..., str]] = dict(callbacks or {})
        self.allow_unsigned_local = allow_unsigned_local
        # Live webhook delivery is unverified without DESKPILOT_TELEGRAM_BOT_TOKEN.
        self.webhook_verified = False
        self.sent_messages: list[dict[str, Any]] = []
        self.answered_callbacks: list[dict[str, Any]] = []

    def _check_webhook(self, webhook_secret_header: str | None) -> None:
        if (
            self.allow_unsigned_local
            and not self.config.webhook_secret.strip()
            and webhook_secret_header is None
        ):
            return
        if not verify_webhook_secret(webhook_secret_header, self.config.webhook_secret):
            raise UnauthorizedApprovalError("Invalid Telegram webhook secret.")

    def _answer(
        self,
        callback_query_id: str,
        text: str,
        *,
        show_alert: bool = False,
    ) -> None:
        self.answered_callbacks.append(
            {
                "callback_query_id": callback_query_id,
                "text": text,
                "show_alert": show_alert,
            }
        )

    def send_proposal(self, prop: ProposalSnapshot) -> dict[str, Any]:
        msg = {
            "chat_id": self.config.allowed_chat_id,
            "text": format_proposal_message(prop),
            "reply_markup": build_proposal_keyboard(prop),
            "simulated": True,
        }
        self.sent_messages.append(msg)
        return msg

    def receive_command(
        self,
        text: str,
        *,
        user_id: int,
        chat_id: int,
        chat_type: str = "private",
        webhook_secret_header: str | None = None,
    ) -> str:
        self._check_webhook(webhook_secret_header)
        reply = handle_command(
            text,
            user_id=user_id,
            chat_id=chat_id,
            chat_type=chat_type,
            config=self.config,
            callbacks=self.callbacks,
        )
        self.sent_messages.append(
            {"chat_id": chat_id, "text": reply, "reply_markup": None, "simulated": True}
        )
        return reply

    def receive_callback(
        self,
        callback_query_id: str,
        data: str,
        *,
        user_id: int,
        chat_id: int,
        chat_type: str = "private",
        webhook_secret_header: str | None = None,
    ) -> str:
        self._check_webhook(webhook_secret_header)
        try:
            authorize_sender(user_id, chat_id, chat_type, self.config)
            action, proposal_id, token = parse_callback_action(data)
        except Exception as exc:
            self._answer(callback_query_id, str(exc), show_alert=True)
            raise

        if action == "appr":
            reply = _require_callback(self.callbacks, "approve")(proposal_id, token)
            self._answer(callback_query_id, "Approval received")
        elif action == "rej":
            reply = _require_callback(self.callbacks, "reject")(proposal_id)
            self._answer(callback_query_id, "Rejection received")
        else:
            reply = _require_callback(self.callbacks, "details")(proposal_id)
            self._answer(callback_query_id, "Details sent")

        self.sent_messages.append(
            {"chat_id": chat_id, "text": reply, "reply_markup": None, "simulated": True}
        )
        return reply
