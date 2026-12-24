from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram.handlers import settings as settings_handler
from telegram.handlers import statistics as statistics_handler
from telegram.handlers.settings.ui import settings_text
from telegram.locales import ru


def _message():
    return SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=100),
        answer=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_statistics_without_account_has_only_green_connect_action(monkeypatch):
    message = _message()
    monkeypatch.setattr(
        statistics_handler.StatisticsService,
        "get_user_accounts",
        AsyncMock(return_value=[]),
    )

    await statistics_handler._show_stats_entry(message, SimpleNamespace())

    text = message.answer.await_args.args[0]
    keyboard = message.answer.await_args.kwargs["reply_markup"]
    assert text == ru.acc_required_statistics
    assert "<b>Статистика</b>" not in text
    assert len(keyboard.inline_keyboard) == 1
    assert keyboard.inline_keyboard[0][0].callback_data == "add_account"
    assert keyboard.inline_keyboard[0][0].style == "success"


@pytest.mark.asyncio
async def test_settings_without_account_uses_the_same_gate(monkeypatch):
    message = _message()
    monkeypatch.setattr(
        settings_handler.AccountService,
        "get_user_accounts",
        AsyncMock(return_value=[]),
    )

    await settings_handler._show_account_select(message, SimpleNamespace())

    text = message.answer.await_args.args[0]
    keyboard = message.answer.await_args.kwargs["reply_markup"]
    assert text == settings_text(ru.acc_required_settings)
    assert len(keyboard.inline_keyboard) == 1
    assert keyboard.inline_keyboard[0][0].callback_data == "add_account"
    assert keyboard.inline_keyboard[0][0].style == "success"
