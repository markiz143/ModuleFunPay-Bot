from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, TelegramObject

logger = logging.getLogger("telegram.reset_confirm")

PREFIX = "rcf"
TTL_SECONDS = 600
_WORDS = ("сбросить", "очистить", "reset", "clear", "скинути", "очистити")
_SKIP_WORDS = ("дату", "date", "поиск", "search", "пошук", "фильтр", "filter", "фільтр", "да,", "yes,", "так,")
_SKIP_CALLBACK = ("confirm", "_yes", ":yes", "rcf:", "av2:", "adm:", "admin", "noop")

_pending: dict[str, dict[str, Any]] = {}


def _label_of(markup: Any, callback_data: str) -> str | None:
    rows = getattr(markup, "inline_keyboard", None) or []
    for row in rows:
        for button in row:
            if getattr(button, "callback_data", None) == callback_data:
                return str(button.text or "")
    return None


def needs_confirmation(label: str | None, callback_data: str) -> bool:
    if not label:
        return False
    low = " ".join(label.lower().split())
    if not any(word in low for word in _WORDS):
        return False
    if any(word in low for word in _SKIP_WORDS) or low.startswith(("да ", "✅")):
        return False
    data = (callback_data or "").lower()
    return not any(marker in data for marker in _SKIP_CALLBACK)


def _clean_label(label: str) -> str:
    text = label.strip()
    while text and not text[0].isalnum():
        text = text[1:]
    text = text.strip()
    return text[:1].lower() + text[1:] if text else "выполнить это действие"


def confirm_text(label: str) -> str:
    return f"⚠️ <b>Подтверждение</b>\n━━━━━━━━━━━━━\nВы действительно хотите {_clean_label(label)}?"


def confirm_markup(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да", callback_data=f"{PREFIX}:y:{token}", style="success")],
        [InlineKeyboardButton(text="‹ Назад", callback_data=f"{PREFIX}:n:{token}")],
    ])


def _drop_expired(now: float) -> None:
    for token in [t for t, item in _pending.items() if now - item["at"] > TTL_SECONDS]:
        _pending.pop(token, None)


async def _edit(message: Any, text: str, markup: Any) -> None:
    if getattr(message, "text", None) is not None:
        await message.edit_text(text, reply_markup=markup)
    else:
        await message.edit_caption(caption=text, reply_markup=markup)


class ResetConfirmMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery) or not event.data or event.message is None:
            return await handler(event, data)
        message = event.message
        if event.data.startswith(f"{PREFIX}:"):
            return await self._answer(event, data, handler)
        label = _label_of(getattr(message, "reply_markup", None), event.data)
        if not needs_confirmation(label, event.data):
            return await handler(event, data)
        now = time.monotonic()
        _drop_expired(now)
        token = uuid.uuid4().hex[:12]
        _pending[token] = {
            "user": event.from_user.id,
            "data": event.data,
            "text": getattr(message, "html_text", None) or "",
            "markup": getattr(message, "reply_markup", None),
            "at": now,
        }
        try:
            await _edit(message, confirm_text(label or ""), confirm_markup(token))
        except Exception as error:
            logger.warning("reset confirm: screen failed: %s", type(error).__name__)
            _pending.pop(token, None)
            try:
                await event.answer("Не удалось открыть подтверждение, попробуйте ещё раз.", show_alert=True)
            except Exception:
                pass
            return None
        try:
            await event.answer()
        except Exception:
            pass
        return None

    async def _answer(self, event: CallbackQuery, data: dict[str, Any], handler) -> Any:
        parts = (event.data or "").split(":")
        token = parts[2] if len(parts) > 2 else ""
        item = _pending.pop(token, None)
        if item is None or item["user"] != event.from_user.id:
            try:
                await event.answer("Кнопка устарела, откройте раздел заново.", show_alert=True)
            except Exception:
                pass
            return None
        if parts[1] == "y":
            original = event.model_copy(update={"data": item["data"]})
            return await handler(original, data)
        try:
            await _edit(event.message, item["text"], item["markup"])
        except Exception as error:
            logger.debug("reset confirm: restore failed: %s", type(error).__name__)
        try:
            await event.answer()
        except Exception:
            pass
        return None
