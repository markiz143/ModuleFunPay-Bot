from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from database.default_messages import ACCOUNT_DEFAULT_MESSAGE_TEMPLATES, DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE, DEFAULT_OFFLINE_MESSAGE_TEMPLATE, DEFAULT_REMINDER_TEMPLATE
from database.models import AccountSettings
from telegram.handlers.settings import messages_chat
from telegram.handlers.settings.messages_chat import _chat_variables
from workers.event_handlers import _apply_template_vars, _offline_template_vars


ROOT = Path(__file__).resolve().parents[1]


def test_account_settings_model_uses_all_standard_message_templates():
    for field, expected in ACCOUNT_DEFAULT_MESSAGE_TEMPLATES.items():
        default = AccountSettings.__table__.c[field].default
        assert default is not None
        assert default.arg == expected


def test_user_approved_reminder_and_confirmation_templates_are_preserved():
    assert DEFAULT_REMINDER_TEMPLATE.startswith("Здравствуйте, $username!")
    assert "Заказ «$order_title» уже выполнен." in DEFAULT_REMINDER_TEMPLATE
    assert "Ссылка на заказ: $order_link" in DEFAULT_REMINDER_TEMPLATE
    assert "**" not in DEFAULT_REMINDER_TEMPLATE

    assert DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE == (
        "Здравствуйте, $username!\n\n"
        "Спасибо, что подтвердили заказ «$order_title».\n\n"
        "Буду благодарен, если вы поделитесь впечатлением и оставите отзыв!\n\n"
        "Оставить отзыв можно здесь: $order_link"
    )


def test_offline_variables_are_listed_only_for_offline_template_editor():
    regular = _chat_variables()
    offline = _chat_variables(include_offline_period=True)

    assert "$offline_start" not in regular
    assert "$offline_end" not in regular
    assert "$offline_start" in offline
    assert "$offline_end" in offline
    assert "начало офлайн-режима" in offline
    assert "окончание офлайн-режима" in offline


@pytest.mark.asyncio
async def test_offline_editor_shows_default_template_and_period_variables(
    monkeypatch,
):
    settings = SimpleNamespace(offline_message_template=None)
    get_settings = AsyncMock(return_value=settings)
    monkeypatch.setattr(
        messages_chat.SettingsService,
        "get_or_create_settings",
        get_settings,
    )
    callback = SimpleNamespace(
        data="om_edit:3",
        from_user=SimpleNamespace(id=100),
        message=SimpleNamespace(
            message_id=77,
            edit_text=AsyncMock(),
        ),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        set_state=AsyncMock(),
        update_data=AsyncMock(),
    )

    await messages_chat._start_edit_offline(
        callback,
        SimpleNamespace(),
        state,
    )

    editor_text = callback.message.edit_text.await_args.args[0]
    assert DEFAULT_OFFLINE_MESSAGE_TEMPLATE in editor_text
    assert (
        "<code>$offline_start</code> — начало офлайн-режима"
        in editor_text
    )
    assert (
        "<code>$offline_end</code> — окончание офлайн-режима"
        in editor_text
    )


def test_offline_period_values_follow_current_start_and_end_settings():
    event = SimpleNamespace(chat_name="buyer", chat_id=123)
    settings = SimpleNamespace(
        offline_time_start="22:30",
        offline_time_end="07:15",
    )

    rendered = _apply_template_vars(
        DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
        _offline_template_vars(settings, event, "Здравствуйте"),
    )
    assert "с 22:30 до 07:15" in rendered

    settings.offline_time_start = "01:00"
    settings.offline_time_end = "09:45"
    updated = _apply_template_vars(
        DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
        _offline_template_vars(settings, event, "Здравствуйте"),
    )
    assert "с 01:00 до 09:45" in updated
    assert rendered != updated


def test_every_documented_dollar_variable_can_be_rendered():
    variable_names = (
        "date", "date_text", "full_date_text", "time", "full_time",
        "username", "message_text", "chat_id", "chat_name", "chat_link",
        "order_id", "order_link", "order_title", "game", "category",
        "category_fullname", "item", "amount", "my_name", "seller",
        "offline_start", "offline_end", "stars", "command",
    )
    supplied = {
        name: f"value-{name}"
        for name in variable_names
        if name not in {
            "date", "date_text", "full_date_text", "time", "full_time",
            "order_link", "chat_link", "my_name", "seller",
        }
    }
    account = SimpleNamespace(username="seller-name")
    rendered = _apply_template_vars(
        " | ".join(f"${name}" for name in variable_names),
        supplied,
        account,
    )

    for name in variable_names:
        assert f"${name}" not in rendered
