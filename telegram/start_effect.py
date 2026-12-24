from __future__ import annotations

import contextvars
import logging
import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger("telegram.start_effect")

CONFETTI_EFFECT_ID = "5046509860389126442"
_MSK = ZoneInfo("Europe/Moscow")
_EFFECT_METHODS = {
    "SendMessage",
    "SendPhoto",
    "SendAnimation",
    "SendVideo",
    "SendSticker",
    "SendDocument",
}

_rejected: set[str] = set()

_pending: contextvars.ContextVar[tuple[int, str] | None] = contextvars.ContextVar(
    "start_effect_pending", default=None
)


def effect_id() -> str:
    return os.getenv("START_EFFECT_ID", CONFETTI_EFFECT_ID).strip()


def is_season(now: datetime | None = None) -> bool:
    now = (now or datetime.now(_MSK)).astimezone(_MSK)
    return now.month == 12 or (now.month == 1 and now.day <= 14)


def arm(chat_id: int, chat_type: str | None, now: datetime | None = None) -> bool:
    effect = effect_id()
    if chat_type != "private" or not effect or not is_season(now):
        _pending.set(None)
        return False
    _pending.set((chat_id, effect))
    return True


def arm_for_message(message: Any) -> bool:
    try:
        chat = getattr(message, "chat", None)
        return arm(int(getattr(chat, "id")), getattr(chat, "type", None))
    except Exception as error:
        _pending.set(None)
        logger.debug("effect not armed: %s", type(error).__name__)
        return False


def take(method: Any) -> str | None:
    pending = _pending.get()
    if pending is None or type(method).__name__ not in _EFFECT_METHODS:
        return None
    if getattr(method, "message_effect_id", None):
        return None
    chat_id, effect = pending
    if effect in _rejected:
        _pending.set(None)
        return None
    try:
        if int(getattr(method, "chat_id", 0)) != chat_id:
            return None
    except (TypeError, ValueError):
        return None
    _pending.set(None)
    return effect or None


def install(bot: Any) -> None:
    from aiogram.client.session.middlewares.base import BaseRequestMiddleware
    from aiogram.exceptions import TelegramBadRequest

    class StartEffectMiddleware(BaseRequestMiddleware):
        async def __call__(self, make_request, bot, method):  # type: ignore[override]
            effect = None
            try:
                effect = take(method)
                if effect:
                    setattr(method, "message_effect_id", effect)
            except Exception as error:
                logger.debug("effect skipped: %s", type(error).__name__)
                effect = None
            if not effect:
                return await make_request(bot, method)
            try:
                return await make_request(bot, method)
            except TelegramBadRequest as error:
                _rejected.add(effect)
                logger.warning("Telegram rejected effect %s: %s", effect, error)
                setattr(method, "message_effect_id", None)
                return await make_request(bot, method)

    session = getattr(bot, "session", None)
    if session is not None:
        session.middleware(StartEffectMiddleware())
