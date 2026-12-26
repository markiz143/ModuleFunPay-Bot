from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from telegram.locales import all_texts

_MENU_KEYS = ("mm_accounts", "mm_statistics", "mm_settings", "mm_plugins", "mm_info")


def leaves_input(text: str | None) -> bool:
    """/start and the main menu buttons are never an answer to a question the bot asked."""
    text = (text or "").strip()
    if not text:
        return False
    if text.split(maxsplit=1)[0].split("@", 1)[0] == "/start":
        return True
    return any(text in all_texts(key) for key in _MENU_KEYS)


class MenuEscapeMiddleware(BaseMiddleware):
    """Drops an unfinished input (Golden Key, proxy, plugin file, template…) when the user goes elsewhere."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and data.get("raw_state") and leaves_input(event.text):
            await data["state"].clear()
            # State filters read this value, not the storage.
            data["raw_state"] = None
        return await handler(event, data)
