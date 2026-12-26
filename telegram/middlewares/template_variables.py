"""Catches mistyped $variables: a buyer would see "$usernam" as plain text."""
from __future__ import annotations

import logging
import re
from difflib import get_close_matches
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from telegram import states as s

logger = logging.getLogger("telegram.template_variables")

KNOWN_VARIABLES = frozenset({
    "date", "date_text", "full_date_text", "time", "full_time",
    "username", "message_text", "chat_id", "chat_name", "chat_link",
    "order_id", "order_link", "order_title", "game", "category",
    "category_fullname", "item", "amount", "my_name", "seller",
    "offline_start", "offline_end", "stars", "command",
})
_VARIABLE_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_TEMPLATE_STATES = frozenset(str(item.state) for item in (
    s.DeliverySG.waiting_delivery_template, s.DeliverySG.waiting_lot_delivery_template,
    s.DeliverySG.waiting_lot_post_delivery_message,
    s.ReviewSG.waiting_template, s.ReviewSG.waiting_general_template,
    s.ReminderSG.waiting_template, s.ReminderSG.waiting_custom_message,
    s.AutoRefundSG.waiting_message_template,
    s.WelcomeSG.waiting_template,
    s.AutoResponderSG.waiting_rule_response, s.AutoResponderSG.waiting_edit_response,
    s.ChatCommandSG.waiting_cmd_response, s.ChatCommandSG.waiting_edit_cmd_response,
    s.OfflineSG.waiting_template,
    s.TemplateSG.waiting_text, s.TemplateSG.waiting_edit_text,
    s.ReviewChatSG.waiting_template, s.ReviewChatSG.waiting_star_template,
    s.ConfirmationChatSG.waiting_template,
    s.VacationSG.waiting_reply_text,
))


def find_typo(text: str) -> tuple[str, str] | None:
    """(typed, suggested) for the first mistyped variable; unrelated $words are left alone."""
    for name in _VARIABLE_RE.findall(text):
        if name in KNOWN_VARIABLES:
            continue
        match = get_close_matches(name.lower(), sorted(KNOWN_VARIABLES), n=1, cutoff=0.7)
        if match:
            return name, match[0]
    return None


class TemplateVariablesMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message) or data.get("raw_state") not in _TEMPLATE_STATES:
            return await handler(event, data)
        typo = find_typo(event.text or event.caption or "")
        if typo is None:
            return await handler(event, data)
        typed, suggested = typo
        try:
            await event.answer(
                f"❌ Переменной <code>${typed}</code> нет.\n\n"
                f"Возможно, вы имели в виду <code>${suggested}</code>.\n"
                "Исправьте текст и отправьте его снова.",
                parse_mode="HTML",
            )
        except Exception as error:
            logger.debug("Could not explain the template typo: %s", type(error).__name__)
        return None
