from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from database.models import User
from services.onboarding_service import OnboardingService
from telegram.handlers import onboarding
from telegram.keyboards.onboarding_keyboards import OnboardingKeyboards


def test_onboarding_copy_and_buttons_follow_the_approved_flow():
    welcome_text = onboarding.WELCOME_TEXT
    assert welcome_text.startswith(
        "👋 <b>Добро пожаловать в Module FunPay</b>\n━━━━━━━━━━━━━\n<b>Module</b> работает"
    )
    assert "до <b>80%</b> времени" in welcome_text
    assert "📲 <b>Как начать</b>\n<blockquote><b>1️⃣ Подключите аккаунт FunPay" in welcome_text
    assert "⚙️ <b>Что уже умеет</b>\n<blockquote expandable><b>📤" in welcome_text
    assert "🧩 Плагины</b></blockquote>" in welcome_text
    assert welcome_text.endswith("Плагины к нему продаются на нашем сайте.")
    assert onboarding.ACCOUNT_TEXT.startswith("🔗 <b>Подключение аккаунта FunPay</b>")
    assert "<code>Golden Key</code>" in onboarding.ACCOUNT_TEXT
    assert "🔑 <b>Как подключить:</b>\n<blockquote>" in onboarding.ACCOUNT_TEXT

    welcome = OnboardingKeyboards.welcome().inline_keyboard
    assert len(welcome) == 2
    assert [(b.text, b.callback_data) for b in welcome[0]] == [("Далее ›", "onb:account")]
    assert welcome[1][0].text == "» Пропустить"
    assert welcome[1][0].callback_data == "onb:skip"
    assert welcome[1][0].style == "primary"

    account = OnboardingKeyboards.account().inline_keyboard
    assert account[0][0].callback_data == "onb:welcome"
    assert account[0][1].callback_data == "onb:connect"
    assert account[1][0].callback_data == "onb:skip"

    all_texts = [button.text for row in welcome + account for button in row]
    assert all_texts.count("» Пропустить") == 2


def test_first_start_language_screen():
    assert "Выберите язык" in onboarding.LANGUAGE_TEXT
    language = OnboardingKeyboards.language().inline_keyboard
    assert [[button.text for button in row] for row in language] == [
        ["🇷🇺", "🇺🇸", "🇺🇦"]
    ]
    assert [button.callback_data for button in language[0]] == [
        "onb:language:ru",
        "onb:language:en",
        "onb:language:uk",
    ]


@pytest.mark.asyncio
async def test_welcome_marks_itself_as_seen_before_sending(monkeypatch):
    mark_started = AsyncMock()
    monkeypatch.setattr(
        onboarding.OnboardingService,
        "mark_started",
        mark_started,
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        answer=AsyncMock(),
    )

    await onboarding.send_welcome(message)

    mark_started.assert_awaited_once_with(100)
    message.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_language_selection_is_saved_before_the_welcome(monkeypatch):
    save_language = AsyncMock(return_value=True)
    set_language_cache = Mock()
    monkeypatch.setattr(
        onboarding.OnboardingService,
        "select_language",
        save_language,
    )
    monkeypatch.setattr(onboarding, "set_lang", set_language_cache)
    monkeypatch.setattr(onboarding.OnboardingService, "mark_started", AsyncMock())
    message = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(
        data="onb:language:uk",
        from_user=SimpleNamespace(id=100),
        message=message,
        answer=AsyncMock(),
    )

    await onboarding.select_language(callback)

    save_language.assert_awaited_once_with(100, "uk")
    set_language_cache.assert_called_once_with(100, "uk")
    assert "Добро пожаловать" in message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_skip_keeps_trial_and_unlocks_main_menu(monkeypatch):
    mark_completed = AsyncMock()
    monkeypatch.setattr(
        onboarding.OnboardingService,
        "mark_completed",
        mark_completed,
    )
    monkeypatch.setattr(
        onboarding,
        "get_strings",
        lambda _user_id: SimpleNamespace(),
    )
    monkeypatch.setattr(
        onboarding.MainMenu,
        "get_keyboard",
        lambda *_args, **_kwargs: "main-menu",
    )
    message = SimpleNamespace(
        delete=AsyncMock(),
        answer=AsyncMock(),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        message=message,
        answer=AsyncMock(),
    )

    await onboarding.skip_onboarding(callback)

    mark_completed.assert_awaited_once_with(100)
    message.answer.assert_awaited_once_with(
        onboarding.MAIN_MENU_PLACEHOLDER,
        reply_markup="main-menu",
    )


@pytest.mark.asyncio
async def test_connect_keeps_menu_hidden_at_golden_key_prompt(monkeypatch):
    from telegram.handlers import accounts

    sequence = []
    start_add = AsyncMock(side_effect=lambda *_args: sequence.append("prompt"))
    mark_completed = AsyncMock(side_effect=lambda *_args: sequence.append("complete"))
    monkeypatch.setattr(accounts, "_start_add_account", start_add)
    monkeypatch.setattr(
        onboarding.OnboardingService,
        "mark_completed",
        mark_completed,
    )
    monkeypatch.setattr(
        onboarding,
        "get_strings",
        lambda _user_id: SimpleNamespace(),
    )
    monkeypatch.setattr(
        onboarding.MainMenu,
        "get_keyboard",
        lambda *_args, **_kwargs: "main-menu",
    )
    message = SimpleNamespace(answer=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        message=message,
        answer=AsyncMock(),
    )

    await onboarding.connect_account(callback, SimpleNamespace(), SimpleNamespace())

    assert sequence == ["prompt", "complete"]
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_language_choice_is_persisted(
    monkeypatch,
    async_session,
):
    @asynccontextmanager
    async def fake_get_session():
        async with async_session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr("services.onboarding_service.get_session", fake_get_session)
    OnboardingService._stage_cache.clear()

    async with async_session() as session:
        session.add(User(id=100, onboarding_stage="language"))
        await session.commit()

    assert await OnboardingService.select_language(100, "en") is True
    assert await OnboardingService.get_entry_stage(100) == "welcome"

    async with async_session() as session:
        assert (await session.get(User, 100)).language == "en"

    await OnboardingService.mark_completed(100)
    assert await OnboardingService.get_entry_stage(100) == "complete"
    OnboardingService._stage_cache.clear()
