import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.project_links import OFFICIAL_CHANNEL_URL
from telegram.handlers import information
from telegram.keyboards.information_keyboards import InformationKeyboards
from telegram.keyboards.main_menu import MainMenu
from telegram.locales import en, ru, uk


def test_information_text_matches_approved_copy():
    plain_text = re.sub(r"</?(?:b|i)>", "", information.INFORMATION_TEXT)

    assert information.INFORMATION_TEXT.startswith("ℹ️ <b>Информация</b>\n━━━━━━━━━━━━━\n")
    assert "📲 Module FunPay — бесплатный бот для продавцов FunPay" in plain_text
    assert "📲 <b>Module FunPay</b>" in information.INFORMATION_TEXT
    assert "⚙️ <b>Что внутри:</b>\n· 👤" in information.INFORMATION_TEXT
    assert "🚀 <b>Проект развивается:</b>\n<blockquote>" in information.INFORMATION_TEXT
    assert "Версия:" not in information.INFORMATION_TEXT
    assert "Статус сервиса:" not in information.INFORMATION_TEXT
    assert "независим" not in information.INFORMATION_TEXT


def test_information_keyboard_has_approved_layout():
    rows = InformationKeyboards.main().inline_keyboard
    assert [len(row) for row in rows] == [1, 1, 2]
    assert rows[0][0].text == "📢 Официальный канал"
    assert rows[0][0].url == OFFICIAL_CHANNEL_URL
    assert rows[0][0].callback_data is None
    assert rows[0][0].style == "success"
    assert (rows[1][0].text, rows[1][0].url, rows[1][0].style) == (
        "👥 Сообщество", "https://t.me/ModuleProject_chat", "success",
    )
    assert [button.text for button in rows[2]] == [
        "👤 Админ проекта",
        "💬 Поддержка",
    ]
    assert rows[2][0].url == "https://t.me/wawader01"
    assert rows[2][0].style == "primary"
    assert rows[2][1].url == "https://t.me/ModuleSupport_bot"
    assert rows[2][1].style == "primary"


def test_information_is_a_full_width_main_menu_button():
    keyboard = MainMenu.get_keyboard(s=ru).keyboard
    assert len(keyboard[-1]) == 1
    assert keyboard[-1][0].text == ru.mm_info
    assert en.mm_info == "ℹ️ Information"
    assert uk.mm_info == "ℹ️ Інформація"


@pytest.mark.asyncio
async def test_information_screen_and_back_button():
    message = SimpleNamespace(answer=AsyncMock(), delete=AsyncMock())

    await information.show_information(message)
    assert message.answer.await_args.args[0] == information.INFORMATION_TEXT

    callback = SimpleNamespace(message=message, answer=AsyncMock())
    await information.close_information(callback)
    callback.answer.assert_awaited_once()
    message.delete.assert_awaited_once()
