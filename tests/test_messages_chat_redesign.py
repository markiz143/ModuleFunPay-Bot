from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import database.session as database_session
import services.status_service as status_service
from database.models import AccountSettings
from services.status_service import (
    STATUS_CHAT_COMMAND,
    latest_status_change_at,
    resolve_status_text,
    scheduled_status_transition_at,
    status_command_for,
    sync_scheduled_status_timestamp,
)
from telegram.handlers.settings import messages_chat as messages_chat_handler
from telegram.handlers.settings import status as status_handler
from telegram.handlers.settings.messages_chat import (
    _chat_variables,
    _parse_random_range,
)
from telegram.keyboards.settings_messages_kb import MessagesKeyboards
from telegram.keyboards.settings_sales_kb import SalesKeyboards
from telegram.keyboards.settings_status_kb import (
    StatusKeyboards,
    quick_status_token,
)
from telegram.locales import ru
from telegram.states import StateData, StatusSG
from workers.event_handlers import _apply_template_vars, _calculate_delay


def _texts(markup):
    return [[button.text for button in row] for row in markup.inline_keyboard]


def _status_settings(**overrides):
    values = {
        "status_enabled": True,
        "status_text": "Обычный статус",
        "status_command": "!status",
        "status_schedule_enabled": True,
        "status_schedule_start": "09:00",
        "status_schedule_end": "18:00",
        "status_schedule_inside_text": "На связи",
        "status_schedule_outside_text": "Вернусь позже",
        "timezone_name": "Europe/Moscow",
        "timezone_offset": 3.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_seller_status_uses_configured_command_and_account_timezone():
    settings = _status_settings(status_command="  !Продавец   Сейчас ")

    assert status_command_for(settings) == "!продавец сейчас"
    assert resolve_status_text(
        settings,
        now=datetime(2026, 8, 3, 8, 0, tzinfo=timezone.utc),
    ) == "На связи"
    assert resolve_status_text(
        settings,
        now=datetime(2026, 8, 3, 19, 0, tzinfo=timezone.utc),
    ) == "Вернусь позже"


def test_seller_status_schedule_supports_overnight_intervals():
    settings = _status_settings(
        status_schedule_start="22:00",
        status_schedule_end="06:00",
    )

    assert resolve_status_text(
        settings,
        now=datetime(2026, 8, 3, 20, 0, tzinfo=timezone.utc),
    ) == "На связи"
    assert resolve_status_text(
        settings,
        now=datetime(2026, 8, 3, 10, 0, tzinfo=timezone.utc),
    ) == "Вернусь позже"


def test_latest_status_change_uses_automatic_schedule_boundary():
    settings = _status_settings(
        status_set_at=datetime(2026, 8, 4, 8, 0, tzinfo=timezone.utc),
    )
    now = datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc)

    assert scheduled_status_transition_at(settings, now=now) == datetime(
        2026,
        8,
        24,
        6,
        0,
        tzinfo=timezone.utc,
    )
    assert latest_status_change_at(settings, now=now) == datetime(
        2026,
        8,
        24,
        6,
        0,
        tzinfo=timezone.utc,
    )


def test_equal_schedule_statuses_do_not_create_fake_change():
    settings = _status_settings(
        status_schedule_inside_text="Одинаково",
        status_schedule_outside_text="Одинаково",
    )

    assert scheduled_status_transition_at(
        settings,
        now=datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc),
    ) is None


def test_scheduled_status_transition_is_persisted(monkeypatch):
    settings = _status_settings(
        account_id=7,
        status_set_at=datetime(2026, 8, 4, 8, 0, tzinfo=timezone.utc),
    )
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = settings

    @contextmanager
    def fake_session():
        yield session

    monkeypatch.setattr(status_service, "get_session_sync", fake_session)
    now = datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc)

    assert sync_scheduled_status_timestamp(7, now=now) is True
    assert settings.status_set_at == datetime(
        2026,
        8,
        24,
        6,
        0,
        tzinfo=timezone.utc,
    )
    session.commit.assert_called_once()
    assert sync_scheduled_status_timestamp(7, now=now) is False
    session.commit.assert_called_once()


def test_my_commands_use_color_for_enabled_state():
    markup = MessagesKeyboards.commands_list(
        7,
        [
            SimpleNamespace(id=1, command="!продавец", is_active=True),
            SimpleNamespace(id=2, command="!команды", is_active=False),
        ],
        s=ru,
    )

    assert markup.inline_keyboard[0][0].style == "success"
    assert markup.inline_keyboard[1][0].style == "danger"


def test_messages_chat_main_menu_has_requested_layout():
    markup = MessagesKeyboards.messages_menu(
        7, True, False, True, False, True, False, True, s=ru
    )

    assert _texts(markup) == [
        ["👋 Приветственное сообщение"],
        ["⌨️ Команды в чате", "🤖 Автоответчик"],
        ["🌙 Оффлайн-сообщение", "⭐ Автоответ на отзыв"],
        ["✅ Автоответ на подтверждение"],
        ["🚦 Статус продавца", "📋 Заготовки"],
        [ru.btn_back],
    ]


def test_empty_rule_and_command_counts_are_omitted():
    responder = MessagesKeyboards.responder_menu(7, False, 0, s=ru)
    commands = MessagesKeyboards.commands_menu(7, False, 0, s=ru)

    assert all("(0)" not in text for row in _texts(responder) for text in row)
    assert all("(0)" not in text for row in _texts(commands) for text in row)


def test_welcome_delay_random_range_is_green_and_custom_is_not():
    markup = MessagesKeyboards.welcome_delay(7, 3, 10, s=ru)
    random_button, custom_button = markup.inline_keyboard[-2]

    assert random_button.text == "🎲 Случайно: 3–10 сек"
    assert random_button.style == "success"
    assert custom_button.text == "✏️ Указать своё"
    assert custom_button.style == "primary"


def test_command_detail_uses_action_toggles_and_notification_delete():
    markup = MessagesKeyboards.command_detail(
        7, 11, True, False, 3, 10, True, s=ru
    )
    buttons = [button for row in markup.inline_keyboard for button in row]

    assert buttons[0].text == "⏸ Отключить"
    assert buttons[0].style == "danger"
    notify = next(button for button in buttons if "Уведомление" in button.text)
    assert notify.text == "🔕 Уведомление"
    assert notify.style == "danger"
    assert any(button.text == "🗑 Удалить текст уведомления" for button in buttons)


def test_delete_confirmation_cancel_buttons_are_gray():
    rule = MessagesKeyboards.rule_delete_confirm(7, 11, s=ru)
    template = MessagesKeyboards.template_delete_confirm(7, 12, s=ru)
    notify = MessagesKeyboards.command_notify_text_delete_confirm(7, 13, s=ru)
    command = MessagesKeyboards.command_delete_confirm(7, 14, s=ru)

    assert rule.inline_keyboard[0][1].style is None
    assert template.inline_keyboard[0][1].style is None
    assert [button.text for button in notify.inline_keyboard[0]] == [
        "🗑 Удалить",
        ru.btn_cancel,
    ]
    assert notify.inline_keyboard[0][1].style is None
    assert command.inline_keyboard[0][1].style is None


def test_rules_list_uses_rule_state_colors():
    markup = MessagesKeyboards.rules_list(
        7,
        [
            SimpleNamespace(id=11, keywords="включено", is_active=True),
            SimpleNamespace(id=12, keywords="выключено", is_active=False),
        ],
        s=ru,
    )

    assert markup.inline_keyboard[0][0].style == "success"
    assert markup.inline_keyboard[1][0].style == "danger"


@pytest.mark.asyncio
async def test_message_editors_show_current_values(monkeypatch):
    rule = SimpleNamespace(
        keywords="оплата, заказ",
        response_text="Текущий ответ правила",
    )
    command = SimpleNamespace(response_text="Текущий ответ команды")
    template = SimpleNamespace(
        name="Текущее название",
        text="Текущий текст заготовки",
    )
    monkeypatch.setattr(
        messages_chat_handler.SettingsService,
        "get_responder_rule_by_id",
        AsyncMock(return_value=rule),
    )
    monkeypatch.setattr(
        messages_chat_handler.SettingsService,
        "get_chat_command_by_id",
        AsyncMock(return_value=command),
    )
    monkeypatch.setattr(
        messages_chat_handler.SettingsService,
        "get_message_template_by_id",
        AsyncMock(return_value=template),
    )
    state = SimpleNamespace(
        set_state=AsyncMock(),
        update_data=AsyncMock(),
    )

    async def render(handler, data):
        callback = SimpleNamespace(
            data=data,
            from_user=SimpleNamespace(id=1),
            message=SimpleNamespace(
                message_id=20,
                edit_text=AsyncMock(),
            ),
            answer=AsyncMock(),
        )
        await handler(callback, MagicMock(), state)
        return callback.message.edit_text.await_args.args[0]

    create_keywords_text = await render(
        messages_chat_handler._start_create_rule,
        "set_ar:create:7",
    )
    keywords_text = await render(
        messages_chat_handler._start_edit_rule_keywords,
        "set_ar:rule_kw:7:11",
    )
    rule_response_text = await render(
        messages_chat_handler._start_edit_rule_response,
        "set_ar:rule_resp:7:11",
    )
    command_response_text = await render(
        messages_chat_handler._start_edit_command_response,
        "set_cc:cmd_resp:7:12",
    )
    template_name_text = await render(
        messages_chat_handler._start_edit_template_name,
        "set_mt:edit_name:7:13",
    )
    template_text = await render(
        messages_chat_handler._start_edit_template_text,
        "set_mt:edit_text:7:13",
    )

    assert "<code>через запятую</code>" in create_keywords_text
    assert "<code>с новой строки</code>" in create_keywords_text
    assert "<code>оплата, заказ</code>" in keywords_text
    assert "<code>через запятую</code>" in keywords_text
    assert "<code>с новой строки</code>" in keywords_text
    assert "<code>Текущий ответ правила</code>" in rule_response_text
    assert "Переменные" in rule_response_text
    assert "<code>Текущий ответ команды</code>" in command_response_text
    assert "Переменные" in command_response_text
    assert "<code>Текущее название</code>" in template_name_text
    assert "<code>Текущий текст заготовки</code>" in template_text
    assert "Переменные" in template_text


def test_status_menu_always_shows_controls_and_uses_colors():
    settings = SimpleNamespace(
        status_enabled=False,
        status_in_welcome=False,
        status_schedule_enabled=False,
    )
    markup = StatusKeyboards.status_menu(7, settings, s=ru)
    buttons = [button for row in markup.inline_keyboard for button in row]

    assert buttons[0].text == "▶️ Включить"
    assert buttons[0].style == "success"
    assert any(button.text == ru.status_edit_btn for button in buttons)
    assert any(button.text == ru.status_quick_btn for button in buttons)


def test_quick_status_edit_cancel_returns_to_same_status():
    token = quick_status_token("Второй")
    markup = StatusKeyboards.cancel_input(7, quick_token=token, s=ru)

    assert markup.inline_keyboard[0][0].callback_data == (
        f"set_status:quick_detail:7:{token}"
    )


@pytest.mark.asyncio
async def test_quick_status_edit_save_returns_to_same_status(monkeypatch):
    monkeypatch.setattr(
        status_handler.StatusService,
        "edit_quick_status_value",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        status_handler.StatusService,
        "get_quick_statuses",
        AsyncMock(return_value=["Первый", "Обновлённый"]),
    )
    monkeypatch.setattr(
        status_handler.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=SimpleNamespace(status_text="Обновлённый")),
    )
    state = SimpleNamespace(
        get_state=AsyncMock(
            return_value=StatusSG.waiting_edit_quick_status.state
        ),
        get_data=AsyncMock(return_value={
            StateData.SETTINGS_ACCOUNT_ID: 7,
            StateData.SETTINGS_PROMPT_MESSAGE_ID: 20,
            "quick_original_text": "Второй",
            "quick_token": quick_status_token("Второй"),
        }),
        clear=AsyncMock(),
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        text="Обновлённый",
        chat=SimpleNamespace(id=10),
        message_id=30,
        answer=AsyncMock(),
    )
    bot = SimpleNamespace(
        delete_message=AsyncMock(),
        edit_message_text=AsyncMock(),
    )

    await status_handler._handle_text(message, bot, state)

    status_handler.StatusService.edit_quick_status_value.assert_awaited_once_with(
        7,
        "Второй",
        "Обновлённый",
    )
    text = bot.edit_message_text.await_args.args[0]
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert "📌 Статус: <code>Обновлённый</code>" in text
    assert any(
        button.callback_data
        == f"set_status:edit_quick:7:{quick_status_token('Обновлённый')}"
        for row in markup.inline_keyboard
        for button in row
    )


def test_status_chat_command_is_fixed():
    assert STATUS_CHAT_COMMAND == "!status"


def test_zero_delays_are_shown_as_none_in_messages_and_sales():
    message_menus = (
        MessagesKeyboards.welcome_menu(7, False, 0, s=ru),
        MessagesKeyboards.rule_detail(7, 11, True, 0, s=ru),
        MessagesKeyboards.command_detail(7, 12, True, delay=0, s=ru),
        MessagesKeyboards.offline_menu(7, False, delay=0, s=ru),
        MessagesKeyboards.review_chat_message_menu(7, False, 0, s=ru),
        MessagesKeyboards.confirmation_chat_message_menu(7, False, 0, s=ru),
    )
    message_delay_selectors = (
        MessagesKeyboards.welcome_delay(7, 0, s=ru),
        MessagesKeyboards.rule_delay(7, 11, 0, s=ru),
        MessagesKeyboards.cmd_delay(7, 12, 0, s=ru),
        MessagesKeyboards.offline_delay_menu(7, 0, s=ru),
        MessagesKeyboards.review_chat_message_delay(7, 0, s=ru),
        MessagesKeyboards.confirmation_chat_message_delay(7, 0, s=ru),
    )
    sales_menus = (
        SalesKeyboards.auto_delivery_menu(7, False, 0, 0, 0, 0, 0, s=ru),
        SalesKeyboards.reviews_menu(7, False, 0, 0, 0, s=ru),
        SalesKeyboards.reminder_menu(7, False, 0, False, s=ru),
        SalesKeyboards.auto_refund_menu(
            7, False, 2, 0, 0, False, False, s=ru
        ),
    )

    for markup in message_menus + sales_menus:
        delay_buttons = [
            button.text
            for row in markup.inline_keyboard
            for button in row
            if "Задержка" in button.text
            or button.text.startswith("⏱ Cooldown")
        ]
        assert delay_buttons
        assert all("Нет" in label and "0 сек" not in label for label in delay_buttons)

    for markup in message_delay_selectors:
        labels = [button.text for row in markup.inline_keyboard for button in row]
        assert "Нет" in labels
        assert "0 сек" not in labels

    assert "Нет" in [
        button.text
        for row in SalesKeyboards.delivery_delay(7, 0, s=ru).inline_keyboard
        for button in row
    ]
    assert "Нет" in [
        button.text
        for row in SalesKeyboards.review_delay(7, 0, s=ru).inline_keyboard
        for button in row
    ]
    assert "Нет" in [
        button.text
        for row in SalesKeyboards.auto_refund_delay(7, 0, s=ru).inline_keyboard
        for button in row
    ]


def test_new_account_delay_defaults_are_disabled():
    delay_fields = (
        "auto_delivery_delay",
        "review_response_delay",
        "welcome_message_delay",
        "auto_responder_delay",
        "offline_delay",
        "review_chat_message_delay",
        "confirmation_chat_message_delay",
        "reminder_delay",
        "auto_refund_delay",
    )

    assert all(
        AccountSettings.__table__.c[field].default.arg == 0
        for field in delay_fields
    )


def test_review_star_template_uses_change_and_reset_actions():
    inherited = MessagesKeyboards.rcm_star_detail(7, 5, False, s=ru)
    individual = MessagesKeyboards.rcm_star_detail(7, 5, True, s=ru)
    inherited_labels = [
        button.text for row in inherited.inline_keyboard for button in row
    ]
    individual_labels = [
        button.text for row in individual.inline_keyboard for button in row
    ]

    assert "✏️ Изменить" in inherited_labels
    assert "🔄 Сбросить" not in inherited_labels
    assert "✏️ Изменить" in individual_labels
    assert "🔄 Сбросить" in individual_labels


@pytest.mark.asyncio
async def test_review_star_reset_deletes_individual_record_and_returns_to_star(
    monkeypatch,
):
    template = object()
    session = MagicMock()
    session.query.return_value.filter_by.return_value.first.return_value = template

    @contextmanager
    def fake_get_session_sync():
        yield session

    monkeypatch.setattr(
        database_session,
        "get_session_sync",
        fake_get_session_sync,
    )
    show_detail = AsyncMock()
    monkeypatch.setattr(
        messages_chat_handler,
        "_show_rcm_star_detail",
        show_detail,
    )

    target_callback = MagicMock()
    callback = MagicMock()
    callback.data = "set_rcm:star_del:7:5"
    callback.model_copy.return_value = target_callback
    bot = MagicMock()
    state = MagicMock()

    await messages_chat_handler._delete_rcm_star_template(
        callback, bot, state
    )

    session.delete.assert_called_once_with(template)
    callback.model_copy.assert_called_once_with(
        update={"data": "set_rcm:star:7:5"}
    )
    show_detail.assert_awaited_once_with(target_callback, bot, state)


def test_chat_link_variable_is_available_and_rendered():
    variables = _chat_variables(include_chat=True)
    rendered = _apply_template_vars(
        "$chat_link",
        {"chat_id": "12345"},
    )

    assert "$chat_link" in variables
    assert rendered == "https://funpay.com/chat/?node=12345"


def test_random_range_parser_and_delay_calculation():
    assert _parse_random_range("3-10") == (3, 10)
    assert _parse_random_range("3 — 10") == (3, 10)
    assert 3 <= _calculate_delay(3, 10) <= 10
