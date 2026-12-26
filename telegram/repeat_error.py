"""A second identical mistake must be visible too.

Input handlers edit one prompt message. Telegram refuses an edit with the same text,
so a repeated wrong answer used to look like silence.
"""
from __future__ import annotations

import contextvars
from typing import Any

_answering_message: contextvars.ContextVar[bool] = contextvars.ContextVar("answering_message", default=False)


async def message_middleware(handler, event, data):
    token = _answering_message.set(True)
    try:
        return await handler(event, data)
    finally:
        _answering_message.reset(token)


def install(bot: Any) -> None:
    from aiogram.client.session.middlewares.base import BaseRequestMiddleware
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText

    class RepeatErrorMiddleware(BaseRequestMiddleware):
        async def __call__(self, make_request, bot, method):  # type: ignore[override]
            try:
                return await make_request(bot, method)
            except TelegramBadRequest as error:
                if (
                    not _answering_message.get()
                    or not isinstance(method, EditMessageText)
                    or "❌" not in (method.text or "")
                    or "not modified" not in str(error).lower()
                ):
                    raise
                method.text = method.text.replace("❌", "⚠️", 1)
                return await make_request(bot, method)

    session = getattr(bot, "session", None)
    if session is not None:
        session.middleware(RepeatErrorMiddleware())
