from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.owners import is_bot_owner

PRIVATE_BOT_TEXT = "🔒 Это личный бот продавца."


class OwnerOnlyMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and event.chat.type != "private":
            return None
        user = getattr(event, "from_user", None)
        if user is not None and is_bot_owner(user.id):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(PRIVATE_BOT_TEXT)
        elif isinstance(event, Message):
            await event.answer(PRIVATE_BOT_TEXT)
        return None
