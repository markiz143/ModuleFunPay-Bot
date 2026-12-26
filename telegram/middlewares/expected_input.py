"""A picture, sticker, voice or file sent where the bot waits for text gets an answer, not silence."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

TEXT_ONLY = "❌ Сюда подойдёт только текст. Напишите его сообщением."
TEXT_OR_PHOTO = "❌ Сюда подойдёт только текст или картинка."
TEXT_OR_FILE = "❌ Сюда подойдёт только текст или файл .txt."

_USER_MEDIA = frozenset({
    "photo", "sticker", "voice", "video", "video_note", "audio", "document", "animation",
    "location", "venue", "contact", "poll", "dice", "story",
})


def _expected() -> dict[str, tuple[frozenset[str], str]]:
    """State → the media it accepts besides text, and what to answer to the rest."""
    from telegram import states as s
    from telegram.handlers.notification_callbacks import BuyerReplyState

    groups = (
        s.AccountSG, s.DeliverySG, s.ReviewSG, s.ReminderSG, s.AutoRefundSG, s.WelcomeSG, s.AutoResponderSG,
        s.ChatCommandSG, s.OfflineSG, s.TemplateSG, s.ReviewChatSG, s.ConfirmationChatSG, s.AutoRaiseSG, s.LotSG,
        s.FinancesSG, s.NotificationsSG, s.StatusSG, s.StatisticsSG, s.OtherSG, s.VacationSG,
    )
    expected = {str(item.state): (frozenset(), TEXT_ONLY) for group in groups for item in group.__states__}
    expected[str(s.LotPublishSG.link.state)] = (frozenset(), TEXT_ONLY)
    for item in (
        BuyerReplyState.waiting_message, s.DeliverySG.waiting_lot_post_delivery_message,
        s.AutoRefundSG.waiting_message_template, s.WelcomeSG.waiting_template,
        s.AutoResponderSG.waiting_rule_response, s.AutoResponderSG.waiting_edit_response,
        s.ChatCommandSG.waiting_cmd_response, s.ChatCommandSG.waiting_edit_cmd_response,
        s.OfflineSG.waiting_template, s.ReviewChatSG.waiting_template, s.ReviewChatSG.waiting_star_template,
        s.ConfirmationChatSG.waiting_template,
    ):
        expected[str(item.state)] = (frozenset({"photo"}), TEXT_OR_PHOTO)
    for item in (s.DeliverySG.waiting_add_products, s.DeliverySG.waiting_add_products_file):
        expected[str(item.state)] = (frozenset({"document"}), TEXT_OR_FILE)
    return expected


class ExpectedInputMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._states: dict[str, tuple[frozenset[str], str]] | None = None
        self._last_album: str | None = None

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("raw_state")
        if not state or not isinstance(event, Message) or event.content_type not in _USER_MEDIA:
            return await handler(event, data)
        if self._states is None:
            self._states = _expected()
        accepted, answer = self._states.get(state, (_USER_MEDIA, ""))
        if event.content_type in accepted:
            return await handler(event, data)
        # Telegram sends an album as separate messages: one answer is enough.
        if event.media_group_id and event.media_group_id == self._last_album:
            return None
        self._last_album = event.media_group_id
        await event.answer(answer)
        return None
