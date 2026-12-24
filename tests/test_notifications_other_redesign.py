from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services.timezone_defaults import (
    timezone_name_for_language,
    timezone_offset_for_language,
)
from telegram.handlers.settings.notifications import _next_notification_format
from telegram.handlers.settings.other import (
    _parse_vacation_cooldown_range,
    _process_timezone_page_input,
    _set_lang,
    _start_timezone_page_input,
    _vacation_reply_menu_text,
)
from telegram.keyboards.settings_notifications_kb import (
    INLINE_SEPARATOR,
    NOTIFICATION_TYPES,
    NotificationsKeyboards,
)
from telegram.keyboards.settings_other_kb import OtherKeyboards
from telegram.locales import ru
from telegram.states import OtherSG
from workers import event_handlers


def _texts(markup):
    return [[button.text for button in row] for row in markup.inline_keyboard]


def test_notification_buttons_follow_requested_rows_and_bulk_controls():
    enabled = SimpleNamespace(**{
        field: True for field, _, _ in NOTIFICATION_TYPES
    })
    markup = NotificationsKeyboards.notifications_menu(7, enabled, s=ru)
    rows = _texts(markup)

    assert [len(row) for row in rows[:9]] == [
        2, 2, 2, 2, 2, 2, 2, 2, 1,
    ]
    assert rows[0] == ["📦 Новый заказ", "💬 Новое сообщение"]
    assert rows[3] == ["📭 Товар закончился", "🔔 Напоминание отправлено"]
    assert rows[4] == ["⛔ Аккаунт выключился", "✅ Аккаунт восстановлен"]
    assert rows[5] == ["🔌 Прокси выключился", "🌐 Прокси восстановлен"]
    assert rows[7] == ["↩️ Возврат средств", "🔁 Автовозврат"]
    assert rows[8] == ["💸 Автовывод"]
    assert rows[9] == [INLINE_SEPARATOR]
    assert markup.inline_keyboard[9][0].callback_data == "set_ntf:noop:7"
    assert markup.inline_keyboard[9][0].style is None
    assert rows[10] == ["🟢 Включить все", "🔴 Выключить все"]
    assert markup.inline_keyboard[10][0].style == "success"
    assert markup.inline_keyboard[10][1].style == "danger"
    assert markup.inline_keyboard[10][0].callback_data == "set_ntf:all_on:7"
    assert markup.inline_keyboard[10][1].callback_data == "set_ntf:all_off:7"
    assert rows[11] == [ru.notif_settings_btn]

    disabled = SimpleNamespace(**{
        field: False for field, _, _ in NOTIFICATION_TYPES
    })
    disabled_markup = NotificationsKeyboards.notifications_menu(7, disabled, s=ru)
    assert _texts(disabled_markup)[10] == [
        "🟢 Включить все",
        "🔴 Выключить все",
    ]


def test_dnd_and_format_use_compact_direct_controls():
    markup = NotificationsKeyboards.dnd_menu(
        7,
        True,
        "23:00",
        "08:00",
        s=ru,
    )
    assert _texts(markup) == [
        ["⏸ Отключить"],
        ["🌙 Начало: 23:00", "☀️ Конец: 08:00"],
        ["‹ Назад"],
    ]
    assert markup.inline_keyboard[0][0].style == "danger"
    assert _next_notification_format("detailed") == "brief"
    assert _next_notification_format("brief") == "detailed"


def test_language_and_timezone_selection_use_color_without_checkmarks():
    language_markup = OtherKeyboards.lang_menu(7, "en", s=ru)
    assert _texts(language_markup)[0] == ["🇷🇺", "🇺🇸", "🇺🇦"]
    assert [button.style for button in language_markup.inline_keyboard[0]] == [
        "primary",
        "success",
        "primary",
    ]

    timezone_markup = OtherKeyboards.timezone_picker(
        7,
        3.0,
        page=2,
        per_page=6,
    )
    selected = [
        button
        for row in timezone_markup.inline_keyboard
        for button in row
        if "Москва" in button.text
    ][0]
    assert "✅" not in selected.text
    assert "(МСК)" not in selected.text
    assert selected.style == "success"
    assert [button.text for button in timezone_markup.inline_keyboard[-2]] == [
        "◀️",
        "2 / 4",
        "▶️",
    ]
    assert (
        timezone_markup.inline_keyboard[-2][1].callback_data
        == "set_ot:tz_page_input:7:4:2"
    )
    cancel = OtherKeyboards.timezone_page_input_cancel(7, 2, s=ru)
    assert cancel.inline_keyboard[0][0].callback_data == "set_ot:tz_page:7:2"


@pytest.mark.asyncio
async def test_language_change_only_updates_selected_button():
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    bot = SimpleNamespace(send_message=AsyncMock())

    with (
        patch(
            "telegram.handlers.settings.other.set_lang"
        ) as set_lang_mock,
        patch(
            "telegram.handlers.settings.other.get_strings",
            return_value=ru,
        ),
    ):
        await _set_lang(callback, bot, 7, "en")

    set_lang_mock.assert_called_once_with(42, "en")
    bot.send_message.assert_not_awaited()
    callback.answer.assert_awaited_once()
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert [button.style for button in markup.inline_keyboard[0]] == [
        "primary",
        "success",
        "primary",
    ]


@pytest.mark.asyncio
async def test_timezone_page_indicator_opens_and_applies_direct_page_input():
    state = SimpleNamespace(
        set_state=AsyncMock(),
        update_data=AsyncMock(),
        get_data=AsyncMock(return_value={
            "account_id": 7,
            "total_pages": 4,
            "current_page": 2,
            "prompt_message_id": 55,
        }),
        clear=AsyncMock(),
    )
    callback = SimpleNamespace(
        data="set_ot:tz_page_input:7:4:2",
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(
            message_id=55,
            edit_text=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    await _start_timezone_page_input(callback, state)

    state.set_state.assert_awaited_once_with(OtherSG.waiting_timezone_page)
    callback.message.edit_text.assert_awaited_once()

    message = SimpleNamespace(
        text="3",
        message_id=77,
        chat=SimpleNamespace(id=99),
        from_user=SimpleNamespace(id=42),
    )
    bot = SimpleNamespace(delete_message=AsyncMock())
    show_picker = AsyncMock()
    with patch(
        "telegram.handlers.settings.other._show_timezone_picker",
        show_picker,
    ):
        await _process_timezone_page_input(message, bot, state)

    state.clear.assert_awaited_once()
    assert show_picker.await_args.args[-1] == 3


def test_language_defaults_cover_ru_en_and_uk():
    assert timezone_name_for_language("ru") == "Europe/Moscow"
    assert timezone_offset_for_language("ru") == 3.0
    assert timezone_name_for_language("en") == "America/New_York"
    assert timezone_offset_for_language("en") == -5.0
    assert timezone_name_for_language("uk") == "Europe/Kyiv"
    assert timezone_offset_for_language("uk") == 2.0


def test_vacation_controls_are_always_visible_and_compact():
    markup = OtherKeyboards.vacation_menu(
        7,
        enabled=False,
        deactivate_lots=True,
        reply_enabled=False,
        reply_text_set=False,
        mute_notifications=False,
        accumulate_messages=False,
        pause_automations=True,
    )
    texts = [row[0] for row in _texts(markup)]

    assert "✉️ Текст автоответа" in texts
    assert "⏸ Отключить уведомления" in texts
    assert "📬 Накопительное сообщение" in texts
    assert "🤖 Пауза автоматизации" in texts
    assert all("не задан" not in text.lower() for text in texts)
    assert markup.inline_keyboard[0][0].text == "▶️ Начать отпуск"
    assert markup.inline_keyboard[0][0].style == "success"

    active_markup = OtherKeyboards.vacation_menu(
        7,
        enabled=True,
        deactivate_lots=True,
        reply_enabled=False,
        reply_text_set=False,
        mute_notifications=False,
        accumulate_messages=False,
        pause_automations=True,
    )
    assert active_markup.inline_keyboard[0][0].text == "⏸ Завершить отпуск"
    assert active_markup.inline_keyboard[0][0].style == "danger"

    inactive_root = OtherKeyboards.other_menu(
        7,
        vacation_enabled=False,
        s=ru,
    )
    active_root = OtherKeyboards.other_menu(
        7,
        vacation_enabled=True,
        s=ru,
    )
    assert inactive_root.inline_keyboard[0][1].style == "danger"
    assert active_root.inline_keyboard[0][1].style == "success"


def test_vacation_reply_and_cooldown_menus_show_current_state():
    empty = OtherKeyboards.vacation_reply_text_menu(
        7,
        24,
        None,
        has_text=False,
    )
    assert empty.inline_keyboard[0][0].text == "➕ Добавить текст"

    configured = OtherKeyboards.vacation_reply_text_menu(
        7,
        3,
        12,
        has_text=True,
    )
    assert configured.inline_keyboard[0][0].text == "✏️ Изменить текст"
    assert configured.inline_keyboard[1][0].text == "⏱ Колдаун: 3–12 ч"

    picker = OtherKeyboards.vacation_cooldown_picker(7, 3, 12)
    random_button, custom_button = picker.inline_keyboard[-2]
    assert random_button.text == "🎲 Случайно: 3–12 ч"
    assert random_button.style == "success"
    assert custom_button.text == "✏️ Указать своё"
    assert _parse_vacation_cooldown_range("3-12") == (3, 12)


def test_vacation_reply_menu_hides_empty_placeholder_and_variables():
    empty = _vacation_reply_menu_text(None)
    configured = _vacation_reply_menu_text("Привет, $username")

    assert "не задан" not in empty.lower()
    assert "Переменные" not in empty
    assert "Переменные" not in configured
    assert "Привет, $username" in configured


def test_vacation_runtime_supports_full_chat_variable_set(monkeypatch):
    settings = SimpleNamespace(
        vacation_reply_text=(
            "$username|$message_text|$chat_id|$chat_name|"
            "$chat_link|$my_name"
        ),
        vacation_reply_cooldown=3,
        vacation_reply_cooldown_max=12,
        timezone_offset=3.0,
    )
    event = SimpleNamespace(chat_name="buyer", chat_id=123)
    account = SimpleNamespace(username="seller")

    rendered = event_handlers._render_vacation_reply(
        settings,
        event,
        "hello",
        account,
    )
    assert rendered == (
        "buyer|hello|123|buyer|"
        "https://funpay.com/chat/?node=123|seller"
    )

    monkeypatch.setattr(event_handlers.random, "randint", lambda start, end: 7)
    assert event_handlers._vacation_reply_cooldown_hours(settings) == 7
