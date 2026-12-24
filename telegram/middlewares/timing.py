from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

logger = logging.getLogger("telegram.middlewares.timing")

SLOW_THRESHOLD_MS = 300


class TimingMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)

        started = time.monotonic()
        cb_data = event.data or "?"
        user_id = event.from_user.id if event.from_user else 0

        try:
            return await handler(event, data)
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000
            level = logging.WARNING if elapsed_ms >= SLOW_THRESHOLD_MS else logging.INFO
            logger.log(
                level,
                "cb timing | user=%s | data=%s | %.0fms",
                user_id, cb_data, elapsed_ms,
            )
