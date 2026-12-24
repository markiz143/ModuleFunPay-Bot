from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from database.models import (
    AccountSettings,
    AutoResponderRule,
    ChatCommand,
    FunPayAccount,
    MessageTemplate,
    ReviewChatMessageTemplate,
    ReviewResponseTemplate,
    User,
)
from services import settings_transfer
from services.settings_transfer import (
    FORMAT_NAME,
    FORMAT_VERSION,
    SettingsTransferError,
    apply_import,
    build_export_payload,
    normalize_payload,
    preview_import,
)
from telegram.handlers.settings.import_export import (
    _display_transfer_value,
    _render_import_change,
)
from telegram.keyboards.settings_import_export_kb import ImportExportKeyboards


@asynccontextmanager
async def _patched_session(async_session):
    session = async_session()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


def _patch_transfer_session(monkeypatch, async_session):
    monkeypatch.setattr(
        settings_transfer,
        "get_session",
        lambda: _patched_session(async_session),
    )


async def _seed_complete_settings(async_session, account_id: int = 1):
    async with async_session() as session:
        session.add(User(id=100, username="owner"))
        session.add(
            FunPayAccount(
                id=account_id,
                user_id=100,
                username=f"seller-{account_id}",
                golden_key_encrypted=f"golden-{account_id}",
                proxy_encrypted=f"proxy-{account_id}",
            )
        )
        session.add(
            AccountSettings(
                account_id=account_id,
                welcome_message_enabled=True,
                welcome_message_template="Здравствуйте!",
                welcome_message_image_id=101,
                welcome_message_telegram_file_id="tg-welcome",
                welcome_message_delay=3,
                welcome_message_delay_max=9,
                welcome_cooldown_hours=12,
                welcome_cooldown_hours_max=24,
                offline_message_enabled=True,
                offline_time_start="22:00",
                offline_time_end="08:00",
                offline_delay=4,
                offline_delay_max=10,
                offline_cooldown_hours=6,
                offline_cooldown_hours_max=18,
                offline_message_image_id=102,
                offline_message_telegram_file_id="tg-offline",
                offline_exclusive_mode=True,
                withdrawal_schedule="weekly",
                withdrawal_schedule_time="13:30",
                withdrawal_schedule_day=4,
                notify_low_stock_warning=True,
                notify_auto_withdrawal=True,
                timezone_offset=3.0,
                report_include_orders=True,
                report_include_finances=False,
                status_enabled=True,
                status_text="На связи",
                status_set_at=datetime(2026, 7, 30, 5, 0, tzinfo=timezone.utc),
                status_quick_list='["На связи", "Отошёл"]',
                reminder_enabled=True,
                auto_refund_enabled=True,
                vacation_enabled=True,
                vacation_reply_enabled=True,
                vacation_reply_text="Вернусь завтра",
                withdrawal_card_encrypted="secret-card",
                withdrawal_sbp_phone_encrypted="secret-phone",
                withdrawal_usdt_address_encrypted="secret-wallet",
                vacation_saved_lots="[1, 2]",
                vacation_saved_automations='{"raise": true}',
                vacation_accumulated_messages='["private message"]',
            )
        )
        session.add(
            AutoResponderRule(
                account_id=account_id,
                keywords="цена, стоимость",
                response_text="Цена указана в лоте",
                image_id=201,
                telegram_file_id="tg-rule",
                is_active=True,
                response_delay=2,
                response_delay_max=7,
            )
        )
        session.add(
            ChatCommand(
                account_id=account_id,
                command="!help",
                response_text="Чем помочь?",
                image_id=202,
                telegram_file_id="tg-command",
                is_active=True,
                notify_on_use=True,
                notify_text="Команду использовали",
                response_delay=1,
                response_delay_max=5,
            )
        )
        session.add(
            MessageTemplate(
                account_id=account_id,
                name="Приветствие",
                text="Добрый день!",
                is_active=True,
            )
        )
        session.add(
            ReviewResponseTemplate(
                account_id=account_id,
                stars=5,
                template_text="Спасибо за отзыв!",
                is_active=True,
            )
        )
        session.add(
            ReviewChatMessageTemplate(
                account_id=account_id,
                stars=4,
                template_text="Спасибо за четыре звезды!",
                image_id=203,
                telegram_file_id="tg-review",
                is_active=True,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_export_contains_every_annotated_area_without_secrets(
    async_session,
    monkeypatch,
):
    _patch_transfer_session(monkeypatch, async_session)
    await _seed_complete_settings(async_session)

    payload = await build_export_payload(1)

    assert payload["format"] == FORMAT_NAME
    assert payload["version"] == FORMAT_VERSION
    assert payload["credentials_included"] is False
    assert len(payload["settings"]) == len(settings_transfer.SETTING_DESCRIPTORS)

    expected_fields = {
        "welcome_message_image_id",
        "welcome_message_delay_max",
        "welcome_cooldown_hours",
        "welcome_cooldown_hours_max",
        "offline_time_start",
        "offline_time_end",
        "offline_delay",
        "offline_delay_max",
        "offline_cooldown_hours",
        "offline_cooldown_hours_max",
        "offline_message_image_id",
        "offline_exclusive_mode",
        "withdrawal_schedule_time",
        "withdrawal_schedule_day",
        "notify_low_stock_warning",
        "notify_auto_withdrawal",
        "timezone_offset",
        "report_include_orders",
        "report_include_finances",
        "status_enabled",
        "status_text",
        "status_set_at",
        "status_quick_list",
        "reminder_enabled",
        "auto_refund_enabled",
        "vacation_enabled",
    }
    assert expected_fields <= payload["settings"].keys()
    assert set(payload["collections"]) == {
        "auto_responder_rules",
        "chat_commands",
        "message_templates",
        "review_response_templates",
        "review_chat_message_templates",
    }
    assert payload["collections"]["auto_responder_rules"][0]["keywords"] == (
        "цена, стоимость"
    )
    assert payload["collections"]["chat_commands"][0]["notify_text"] == (
        "Команду использовали"
    )
    assert payload["collections"]["review_chat_message_templates"][0][
        "telegram_file_id"
    ] == "tg-review"

    forbidden = {
        "withdrawal_card_encrypted",
        "withdrawal_sbp_phone_encrypted",
        "withdrawal_usdt_address_encrypted",
        "vacation_saved_lots",
        "vacation_saved_automations",
        "vacation_started_at",
        "vacation_accumulated_messages",
    }
    assert forbidden.isdisjoint(payload["settings"])


@pytest.mark.asyncio
async def test_preview_counts_only_values_that_really_change(
    async_session,
    monkeypatch,
):
    _patch_transfer_session(monkeypatch, async_session)
    await _seed_complete_settings(async_session)
    payload = await build_export_payload(1)

    assert await preview_import(1, payload) == []

    changed = deepcopy(payload)
    changed["settings"]["welcome_cooldown_hours_max"] = 36
    changed["settings"]["report_include_finances"] = True
    changed["collections"]["chat_commands"][0]["response_text"] = "Новый ответ"
    changed["collections"]["message_templates"].append(
        {"name": "Возврат", "text": "Деньги возвращены", "is_active": True}
    )

    changes = await preview_import(1, changed)
    assert len(changes) == 4
    assert {(item.section, item.action) for item in changes} == {
        ("Приветствие", "update"),
        ("Дневной отчёт", "update"),
        ("Команды в чате", "update"),
        ("Заготовки сообщений", "add"),
    }


@pytest.mark.asyncio
async def test_apply_updates_lists_but_keeps_identical_list_rows(
    async_session,
    monkeypatch,
):
    _patch_transfer_session(monkeypatch, async_session)
    await _seed_complete_settings(async_session)
    payload = await build_export_payload(1)

    async with async_session() as session:
        command_before = (
            await session.execute(
                select(ChatCommand).where(ChatCommand.account_id == 1)
            )
        ).scalar_one()
        command_id = command_before.id

    scalar_only = deepcopy(payload)
    scalar_only["settings"]["chat_commands_enabled"] = not scalar_only[
        "settings"
    ]["chat_commands_enabled"]
    changes = await apply_import(1, scalar_only)
    assert len(changes) == 1

    async with async_session() as session:
        command_after = (
            await session.execute(
                select(ChatCommand).where(ChatCommand.account_id == 1)
            )
        ).scalar_one()
        assert command_after.id == command_id

    with_command_change = await build_export_payload(1)
    with_command_change["collections"]["chat_commands"][0][
        "response_text"
    ] = "Обновлённый ответ"
    changes = await apply_import(1, with_command_change)
    assert len(changes) == 1
    assert changes[0].collection_key == "chat_commands"

    async with async_session() as session:
        command = (
            await session.execute(
                select(ChatCommand).where(ChatCommand.account_id == 1)
            )
        ).scalar_one()
        assert command.response_text == "Обновлённый ответ"


def test_old_flat_files_remain_supported_and_secret_fields_are_ignored():
    clean = normalize_payload(
        {
            "welcome_message_enabled": True,
            "ticket_phpsessid_encrypted": "must-not-be-imported",
            "ticket_enabled": True,
        }
    )
    assert clean["settings"] == {"welcome_message_enabled": True}
    assert clean["collections"] == {}

    with pytest.raises(SettingsTransferError):
        normalize_payload({"ticket_phpsessid_encrypted": "only-secret"})


def test_preview_text_and_keyboards_show_only_actionable_flow():
    change = settings_transfer.ImportChange(
        section="Приветствие",
        label="Шаблон",
        action="update",
        old_value="<старый>",
        new_value="<новый>",
    )
    rendered = _render_import_change(1, change)
    assert "&lt;старый&gt;" in rendered
    assert "&lt;новый&gt;" in rendered
    assert _display_transfer_value(
        {"delay": 0, "delay_max": 0},
        "seconds_range",
    ) == "Нет"

    no_changes = ImportExportKeyboards.import_settings_confirm(
        7,
        has_changes=False,
    )
    callbacks = [
        button.callback_data
        for row in no_changes.inline_keyboard
        for button in row
    ]
    assert callbacks == ["set_ie:7"]

    paginated = ImportExportKeyboards.import_diff_back(
        7,
        page=2,
        total_pages=4,
    )
    callbacks = [
        button.callback_data
        for row in paginated.inline_keyboard
        for button in row
    ]
    assert "set_ie:import_diff:7:1" in callbacks
    assert "set_ie:import_diff:7:3" in callbacks
    assert "set_ie:import_apply:7" in callbacks
    assert "set_ie:import_confirm:7" in callbacks
