"""Stops the button's spinner quickly and keeps the hints visible.

Telegram shows only the first answer to a press. So the empty answer waits a moment for the handler's text,
and a text that comes later still reaches the user, as a message.
"""
from __future__ import annotations

import asyncio
import html
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

logger = logging.getLogger("telegram.fast_callback_answer")

ACK_AFTER_SECONDS = 1.0

SELF_ANSWERED_PREFIXES: tuple[str, ...] = ("set_tka:check:",)


def _consume_answer_result(task: asyncio.Task[Any]) -> None:
    try:
        task.result()
    except asyncio.CancelledError:
        return
    except Exception as error:
        logger.debug("Callback acknowledgement failed: %s", type(error).__name__)


class FastCallbackAnswerMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)
        if str(getattr(event, "data", None) or "").startswith(SELF_ANSWERED_PREFIXES):
            return await handler(event, data)

        original_answer = event.answer
        answered = False

        def acknowledge() -> None:
            nonlocal answered
            if answered:
                return
            answered = True

            async def _send_ack() -> Any:
                return await original_answer()

            asyncio.create_task(_send_ack()).add_done_callback(_consume_answer_result)

        timer = asyncio.get_running_loop().call_later(ACK_AFTER_SECONDS, acknowledge)

        async def fast_answer(
            text: str | None = None,
            show_alert: bool | None = None,
            url: str | None = None,
            cache_time: int | None = None,
            **kwargs: Any,
        ) -> Any:
            nonlocal answered
            if not text and not show_alert and not url and not cache_time and not kwargs:
                acknowledge()
                return None
            if answered:
                # Too late for a hint: errors and alerts go to the chat, a passing "done" is not worth a message.
                message = getattr(event, "message", None)
                if text and message is not None and (show_alert or text.startswith(("❌", "⚠️"))):
                    return await message.answer(html.escape(text, quote=False))
                return None
            answered = True
            return await original_answer(
                text=text,
                show_alert=show_alert,
                url=url,
                cache_time=cache_time,
                **kwargs,
            )

        object.__setattr__(event, "answer", fast_answer)
        try:
            return await handler(event, data)
        finally:
            timer.cancel()
            acknowledge()
            object.__setattr__(event, "answer", original_answer)
