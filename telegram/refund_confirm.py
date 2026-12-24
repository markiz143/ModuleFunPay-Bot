from __future__ import annotations

import asyncio
import html
import logging

from aiogram.types import InlineKeyboardButton

logger = logging.getLogger(__name__)

REFUND_CONFIRM_BUTTON = "✅ Подтвердить"
REFUND_CANCEL_BUTTON = "❌ Отмена"
REFUND_DONE_DELETE_DELAY = 3


def _order_number(order_id: object) -> str:
    return html.escape(str(order_id or "").strip().lstrip("#"))


def refund_confirm_text(order_id: object) -> str:
    number = _order_number(order_id)
    link = f'<a href="https://funpay.com/orders/{number}/">#{number}</a>'
    return (
        "↩️ <b>Возврат покупателю</b>\n"
        "━━━━━━━━━━━━━\n\n"
        f"Действительно ли вы хотите сделать возврат средств по заказу {link}?"
    )


def refund_confirm_row(confirm_data: str, cancel_data: str) -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text=REFUND_CONFIRM_BUTTON, callback_data=confirm_data, style="success"),
        InlineKeyboardButton(text=REFUND_CANCEL_BUTTON, callback_data=cancel_data, style="danger"),
    ]


def refund_done_toast(order_id: object) -> str:
    return f"✅ Средства по заказу #{str(order_id or '').strip().lstrip('#')} возвращены"


def delete_later(bot, chat_id: int, message_id: int, delay: float = REFUND_DONE_DELETE_DELAY) -> None:
    async def _delete() -> None:
        await asyncio.sleep(delay)
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception as error:
            logger.debug("Refund service message was not deleted: %s", type(error).__name__)

    asyncio.create_task(_delete())
