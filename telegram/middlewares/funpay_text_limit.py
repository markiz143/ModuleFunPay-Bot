from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from plugin_platform import registry
from services.funpay_message_limits import funpay_text_problem

logger = logging.getLogger("telegram.funpay_text_limit")


def _template_states() -> frozenset[str]:
    from telegram import states as s
    from telegram.handlers.notification_callbacks import BuyerReplyState

    items = [
        s.DeliverySG.waiting_delivery_template, s.DeliverySG.waiting_lot_delivery_template,
        s.DeliverySG.waiting_lot_post_delivery_message,
        s.ReminderSG.waiting_template, s.ReminderSG.waiting_custom_message,
        s.AutoRefundSG.waiting_message_template,
        s.WelcomeSG.waiting_template,
        s.AutoResponderSG.waiting_rule_response, s.AutoResponderSG.waiting_edit_response,
        s.ChatCommandSG.waiting_cmd_response, s.ChatCommandSG.waiting_edit_cmd_response,
        s.ChatCommandSG.waiting_cmd_notify_text,
        s.OfflineSG.waiting_template,
        s.TemplateSG.waiting_text, s.TemplateSG.waiting_edit_text,
        s.ReviewChatSG.waiting_template, s.ReviewChatSG.waiting_star_template,
        s.ConfirmationChatSG.waiting_template,
        s.StatusSG.waiting_status_text, s.StatusSG.waiting_quick_status, s.StatusSG.waiting_edit_quick_status,
        s.StatusSG.waiting_schedule_inside_text, s.StatusSG.waiting_schedule_outside_text,
        s.VacationSG.waiting_reply_text,
        BuyerReplyState.waiting_message,
    ]
    for plugin in registry.plugins():
        if plugin.spec.funpay_text_states is not None:
            items.extend(plugin.spec.funpay_text_states())
    return frozenset(str(item.state) for item in items)


class FunPayTextLimitMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._states: frozenset[str] | None = None

    def states(self) -> frozenset[str]:
        if self._states is None:
            self._states = _template_states()
        return self._states

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message) or not (event.text or event.caption):
            return await handler(event, data)
        state = data.get("state")
        if state is None:
            return await handler(event, data)
        try:
            current = await state.get_state()
        except Exception:
            return await handler(event, data)
        if current not in self.states():
            return await handler(event, data)
        problem = funpay_text_problem(event.text or event.caption)
        if problem is None:
            return await handler(event, data)
        try:
            await event.answer(problem + "\n\nСократите текст и отправьте его снова.")
        except Exception as error:
            logger.debug("Could not explain the FunPay text limit: %s", type(error).__name__)
        return None
