from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from services.onboarding_service import OnboardingService


class OnboardingGateMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        if isinstance(event, Message):
            text = (event.text or "").strip()
            command = text.split(maxsplit=1)[0].split("@", 1)[0] if text else ""
            if command in ("/start", "/support"):
                return await handler(event, data)

        stage = await OnboardingService.get_entry_stage(user.id)
        if stage not in OnboardingService.ENTRY_STAGES:
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            if (event.data or "").startswith("onb:"):
                return await handler(event, data)
            try:
                await event.answer()
            except Exception:
                pass

        return None
