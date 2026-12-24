from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

router = Router(name="file_message")

FILE_DELETE_CALLBACK = "file:del"


def file_delete_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="❌ Отмена",
                callback_data=FILE_DELETE_CALLBACK,
                style="danger",
            )
        ]]
    )


@router.callback_query(F.data == FILE_DELETE_CALLBACK)
async def delete_file_message(callback: CallbackQuery) -> None:
    message = callback.message
    try:
        if message is not None and hasattr(message, "delete"):
            await message.delete()  # type: ignore[union-attr]
    except TelegramBadRequest:
        logger.debug("File message already deleted or too old", exc_info=True)
    await callback.answer()
