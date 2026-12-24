from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

logger = logging.getLogger("telegram.middlewares.debounce")

_DEBOUNCE_WINDOW_SEC = 0.5

_GC_INTERVAL_SEC = 60.0


class DebounceMiddleware(BaseMiddleware):
    def __init__(self, window_sec: float = _DEBOUNCE_WINDOW_SEC) -> None:
        self._window = window_sec
        self._last_seen: dict[tuple[int, str], float] = {}
        self._last_gc = time.monotonic()

    def _gc(self, now: float) -> None:
        if now - self._last_gc < _GC_INTERVAL_SEC:
            return
        cutoff = now - self._window * 4
        dead = [k for k, t in self._last_seen.items() if t < cutoff]
        for k in dead:
            self._last_seen.pop(k, None)
        self._last_gc = now

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery) or event.data is None or event.from_user is None:
            return await handler(event, data)

        now = time.monotonic()
        self._gc(now)

        key = (event.from_user.id, event.data)
        last = self._last_seen.get(key)
        if last is not None and (now - last) < self._window:
            logger.debug(
                "debounce: dropping duplicate callback user=%s data=%s (Δ=%.3fs)",
                event.from_user.id, event.data, now - last,
            )
            try:
                await event.answer()
            except Exception:
                pass
            return None

        self._last_seen[key] = now
        return await handler(event, data)
