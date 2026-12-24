import logging
import re

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.settings_service import SettingsService
from telegram.keyboards.settings_notifications_kb import (
    NotificationsKeyboards, NOTIFICATION_TYPES,
)
from telegram.locales import get_strings
from telegram.handlers.settings.ui import settings_error, settings_screen, settings_text
from telegram.states import NotificationsSG, StateData

logger = logging.getLogger("handlers.settings.notifications")

router = Router()


@router.callback_query(F.data.startswith(f"{NotificationsKeyboards.PREFIX_NTF}:"))
async def handle_notifications(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _route(callback, bot, state)


@router.message(NotificationsSG.waiting_dnd_start)
@router.message(NotificationsSG.waiting_dnd_end)
@router.message(NotificationsSG.waiting_report_time)
async def handle_text_input(message: Message, bot: Bot, state: FSMContext):
    await _handle_text(message, bot, state)


async def _route(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    if len(parts) == 2:
        await _show_notifications_menu(callback, bot)
    elif parts[1] == "toggle":
        await _toggle_notification(callback, bot)
    elif parts[1] == "all_on":
        await _set_all(callback, bot, True)
    elif parts[1] == "all_off":
        await _set_all(callback, bot, False)
    elif parts[1] == "settings":
        await _show_settings(callback, bot)
    elif parts[1] == "dnd":
        await _show_dnd(callback, bot)
    elif parts[1] == "dnd_toggle":
        await _toggle_dnd(callback, bot)
    elif parts[1] == "dnd_start":
        await _start_dnd_time(callback, bot, state, "start")
    elif parts[1] == "dnd_end":
        await _start_dnd_time(callback, bot, state, "end")
    elif parts[1] == "format":
        await _cycle_format(callback, bot)
    elif parts[1] == "fmt_set":
        await _set_format(callback, bot)
    elif parts[1] == "report_config":
        await _show_report_config(callback, bot)
    elif parts[1] == "report_metric":
        await _toggle_report_metric(callback, bot)
    elif parts[1] == "report_all_on":
        await _set_all_metrics(callback, bot, True)
    elif parts[1] == "report_all_off":
        await _set_all_metrics(callback, bot, False)
    elif parts[1] == "report_time":
        await _start_report_time(callback, bot, state)
    await callback.answer()


async def _show_notifications_menu(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[1])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    try:
        await callback.message.edit_text(
            settings_screen(s.notif_menu_title),
            reply_markup=NotificationsKeyboards.notifications_menu(account_id, settings, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise


async def _toggle_notification(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    field = parts[3]
    valid_fields = [f for f, _, _ in NOTIFICATION_TYPES]
    if field not in valid_fields:
        return
    await SettingsService.toggle_setting(account_id, field)
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:{account_id}"})
    await _show_notifications_menu(callback, bot)


async def _set_all(callback: CallbackQuery, bot: Bot, value: bool):
    account_id = int(callback.data.split(":")[2])
    await SettingsService.update_settings(
        account_id,
        {field: value for field, _, _ in NOTIFICATION_TYPES},
    )
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:{account_id}"})
    await _show_notifications_menu(callback, bot)


async def _show_settings(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)

    await callback.message.edit_text(
        s.notif_settings_title,
        reply_markup=NotificationsKeyboards.notification_settings(
            account_id, settings.dnd_enabled, settings.notification_format, s=s,
        ),
    )


async def _show_dnd(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)

    await callback.message.edit_text(
        settings_text(s.notif_dnd_title),
        reply_markup=NotificationsKeyboards.dnd_menu(
            account_id, settings.dnd_enabled,
            settings.dnd_start, settings.dnd_end, s=s,
        ),
    )


async def _toggle_dnd(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.dnd_enabled and settings.dnd_start == settings.dnd_end:
        await callback.message.edit_text(
            settings_error(
                "Не удалось запустить режим <code>Не беспокоить</code>",
                "Начало и конец периода не могут совпадать.",
            ),
            reply_markup=NotificationsKeyboards.dnd_menu(
                account_id,
                settings.dnd_enabled,
                settings.dnd_start,
                settings.dnd_end,
                s=get_strings(callback.from_user.id),
            ),
        )
        return
    await SettingsService.toggle_setting(account_id, "dnd_enabled")
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:dnd:{account_id}"})
    await _show_dnd(callback, bot)


async def _start_dnd_time(callback: CallbackQuery, bot: Bot, state: FSMContext, which: str):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    if which == "start":
        fsm_state = NotificationsSG.waiting_dnd_start
        label = "🌙 <b>Начало</b>"
    else:
        fsm_state = NotificationsSG.waiting_dnd_end
        label = "☀️ <b>Конец</b>"

    await state.set_state(fsm_state)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(f"{label}\n\n{s.notif_dnd_time_prompt}"),
        reply_markup=NotificationsKeyboards.dnd_time_cancel(account_id, s=s),
    )


def _next_notification_format(current: str) -> str:
    return "brief" if current == "detailed" else "detailed"


async def _cycle_format(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    await SettingsService.update_setting(
        account_id,
        "notification_format",
        _next_notification_format(settings.notification_format),
    )
    callback = callback.model_copy(
        update={"data": f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}"}
    )
    await _show_settings(callback, bot)


async def _set_format(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    fmt = parts[3]
    await SettingsService.update_setting(account_id, "notification_format", fmt)
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}"})
    await _show_settings(callback, bot)


async def _start_report_time(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    await state.set_state(NotificationsSG.waiting_report_time)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(f"{s.notif_report_title}\n\n{s.notif_report_time_prompt}"),
        reply_markup=NotificationsKeyboards.report_time_cancel(account_id, s=s),
    )


async def _handle_text(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    current_state = await state.get_state()
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    raw = message.text.strip()

    if current_state == NotificationsSG.waiting_report_time.state:
        cancel_kb = NotificationsKeyboards.report_time_cancel(account_id, s=s)
    else:
        cancel_kb = NotificationsKeyboards.dnd_time_cancel(account_id, s=s)

    if not re.match(r"^\d{1,2}:\d{2}$", raw):
        if prompt_msg_id:
            await bot.edit_message_text(s.notif_dnd_time_invalid, chat_id=message.chat.id, message_id=prompt_msg_id,
                                        reply_markup=cancel_kb)
        else:
            await message.answer(s.notif_dnd_time_invalid)
        return

    parts = raw.split(":")
    hours, minutes = int(parts[0]), int(parts[1])
    if hours > 23 or minutes > 59:
        if prompt_msg_id:
            await bot.edit_message_text(s.notif_dnd_time_invalid_range, chat_id=message.chat.id, message_id=prompt_msg_id,
                                        reply_markup=cancel_kb)
        else:
            await message.answer(s.notif_dnd_time_invalid_range)
        return

    time_str = f"{hours:02d}:{minutes:02d}"

    if current_state == NotificationsSG.waiting_dnd_start.state:
        settings = await SettingsService.get_or_create_settings(account_id)
        if time_str == settings.dnd_end:
            await bot.edit_message_text(
                settings_error(
                    "Не удалось сохранить время",
                    "Начало и конец периода не могут совпадать.",
                ),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=cancel_kb,
            )
            return
        await SettingsService.update_setting(account_id, "dnd_start", time_str)
    elif current_state == NotificationsSG.waiting_dnd_end.state:
        settings = await SettingsService.get_or_create_settings(account_id)
        if time_str == settings.dnd_start:
            await bot.edit_message_text(
                settings_error(
                    "Не удалось сохранить время",
                    "Начало и конец периода не могут совпадать.",
                ),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=cancel_kb,
            )
            return
        await SettingsService.update_setting(account_id, "dnd_end", time_str)
    elif current_state == NotificationsSG.waiting_report_time.state:
        await SettingsService.update_setting(account_id, "daily_report_time", time_str)
        await state.clear()
        settings = await SettingsService.get_or_create_settings(account_id)
        text = s.notif_report_time_saved.format(time=time_str)
        kb = NotificationsKeyboards.report_config_menu(account_id, settings, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
        else:
            await message.answer(text, reply_markup=kb)
        return

    await state.clear()
    settings = await SettingsService.get_or_create_settings(account_id)
    text = s.notif_dnd_title
    kb = NotificationsKeyboards.dnd_menu(account_id, settings.dnd_enabled, settings.dnd_start, settings.dnd_end, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await message.answer(s.notif_dnd_time_saved.format(time=time_str))


async def _show_report_config(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        s.notif_report_title,
        reply_markup=NotificationsKeyboards.report_config_menu(account_id, settings, s=s),
    )


async def _toggle_report_metric(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    field = parts[3]
    valid_fields = [
        "report_include_orders", "report_include_finances", "report_include_automation",
        "report_include_communication", "report_include_reviews", "report_include_items",
        "report_include_balance", "report_include_top_lots",
    ]
    if field not in valid_fields:
        return
    await SettingsService.toggle_setting(account_id, field)
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:report_config:{account_id}"})
    await _show_report_config(callback, bot)


async def _set_all_metrics(callback: CallbackQuery, bot: Bot, value: bool):
    account_id = int(callback.data.split(":")[2])
    fields = [
        "report_include_orders", "report_include_finances", "report_include_automation",
        "report_include_communication", "report_include_reviews", "report_include_items",
        "report_include_balance", "report_include_top_lots",
    ]
    await SettingsService.update_settings(
        account_id,
        {field: value for field in fields},
    )
    callback = callback.model_copy(update={'data': f"{NotificationsKeyboards.PREFIX_NTF}:report_config:{account_id}"})
    await _show_report_config(callback, bot)
