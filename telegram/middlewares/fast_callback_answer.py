from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

logger = logging.getLogger("telegram.fast_callback_answer")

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

        async def _send_ack() -> Any:
            return await original_answer()

        answer_task = asyncio.create_task(_send_ack())
        answer_task.add_done_callback(_consume_answer_result)

        async def fast_answer(
            text: str | None = None,
            show_alert: bool | None = None,
            url: str | None = None,
            cache_time: int | None = None,
            **kwargs: Any,
        ) -> Any:
            if not text and not show_alert and not url and not cache_time and not kwargs:
                return None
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
            object.__setattr__(event, "answer", original_answer)
