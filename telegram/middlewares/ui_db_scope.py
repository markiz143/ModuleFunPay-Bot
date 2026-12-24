from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from database.session import enter_ui_db_scope, exit_ui_db_scope


class UiDbScopeMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        token = enter_ui_db_scope()
        try:
            return await handler(event, data)
        finally:
            exit_ui_db_scope(token)
