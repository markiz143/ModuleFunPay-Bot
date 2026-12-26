import logging
from datetime import datetime, timezone
from html import escape

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.settings_service import SettingsService
from services.status_service import (
    StatusService,
    latest_status_change_at,
    resolve_status_text,
    status_command_for,
)
from telegram.keyboards.settings_status_kb import (
    StatusKeyboards,
    quick_status_token,
)
from telegram.handlers.settings.ui import settings_error, settings_screen, settings_text
from telegram.locales import get_strings
from telegram.states import StatusSG, StateData

logger = logging.getLogger("handlers.settings.status")

router = Router()


def _quick_status_by_token(
    quick_list: list[str],
    token: str,
) -> str | None:
    matches = [
        status
        for status in quick_list
        if quick_status_token(status) == token
    ]
    return matches[0] if len(matches) == 1 else None


def _elapsed_seconds(value) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - value).total_seconds())


@router.callback_query(F.data.startswith(f"{StatusKeyboards.PREFIX_STATUS}:"))
async def handle_status(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _route(callback, bot, state)


@router.message(StatusSG.waiting_status_text)
@router.message(StatusSG.waiting_quick_status)
@router.message(StatusSG.waiting_edit_quick_status)
@router.message(StatusSG.waiting_status_command)
@router.message(StatusSG.waiting_schedule_start)
@router.message(StatusSG.waiting_schedule_end)
@router.message(StatusSG.waiting_schedule_inside_text)
@router.message(StatusSG.waiting_schedule_outside_text)
async def handle_text_input(message: Message, bot: Bot, state: FSMContext):
    await _handle_text(message, bot, state)


async def _route(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    if len(parts) == 2:
        await _show_status_menu(callback, bot)
    elif parts[1] == "toggle":
        await _toggle_status(callback, bot)
    elif parts[1] == "edit":
        await _start_edit_status(callback, bot, state)
    elif parts[1] == "quick":
        await _show_quick_statuses(callback, bot)
    elif parts[1] == "quick_detail":
        await state.clear()
        await _show_quick_status_detail(callback, bot)
    elif parts[1] == "set_quick":
        await _set_quick_status(callback, bot)
    elif parts[1] == "add_quick":
        await _start_add_quick(callback, bot, state)
    elif parts[1] == "edit_quick":
        await _start_edit_quick(callback, bot, state)
    elif parts[1] == "del_quick":
        await _delete_quick_status(callback, bot)
    elif parts[1] == "in_welcome":
        await _toggle_in_welcome(callback, bot)
    elif parts[1] == "command":
        await _start_status_input(
            callback,
            state,
            StatusSG.waiting_status_command,
            "⌨️ <b>Команда статуса</b>",
        )
    elif parts[1] == "schedule":
        await _show_schedule_menu(callback)
    elif parts[1] == "schedule_toggle":
        await _toggle_schedule(callback)
    elif parts[1] == "schedule_start":
        await _start_status_input(
            callback,
            state,
            StatusSG.waiting_schedule_start,
            "🌅 <b>Начало интервала</b>\n\n⬇️ Укажите время в формате <code>ЧЧ:ММ</code>",
            return_to="schedule",
        )
    elif parts[1] == "schedule_end":
        await _start_status_input(
            callback,
            state,
            StatusSG.waiting_schedule_end,
            "🌙 <b>Конец интервала</b>\n\n⬇️ Укажите время в формате <code>ЧЧ:ММ</code>",
            return_to="schedule",
        )
    elif parts[1] == "schedule_inside":
        await _start_status_input(
            callback,
            state,
            StatusSG.waiting_schedule_inside_text,
            "☀️ <b>Статус в интервале</b>",
            return_to="schedule",
        )
    elif parts[1] == "schedule_outside":
        await _start_status_input(
            callback,
            state,
            StatusSG.waiting_schedule_outside_text,
            "🌙 <b>Статус вне интервала</b>",
            return_to="schedule",
        )
    await callback.answer()


async def _build_status_menu_text(settings, account_id: int, s) -> str:
    command = status_command_for(settings)
    body = f"⌨️ Команда: <code>{escape(command)}</code>"
    current_status = resolve_status_text(settings)

    if current_status:
        body += (
            "\n\n🔹 Текущий статус:\n"
            f"<blockquote><code>{escape(current_status)}</code></blockquote>"
        )

        status_changed_at = latest_status_change_at(settings)
        if status_changed_at:
            time_ago = _format_time_diff(_elapsed_seconds(status_changed_at))
            body += f"\n├ Установлен: <code>{time_ago} назад</code>"

        last_action = await StatusService.get_last_manual_action(account_id)
        if last_action:
            action_ago = _format_time_diff(_elapsed_seconds(last_action))
            body += f"\n└ Последнее действие: <code>{action_ago} назад</code>"
        else:
            body += "\n└ Последнее действие: <code>нет данных</code>"
    return settings_screen(s.status_title, body)


async def _show_status_menu(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    account_id = int(callback.data.split(":")[1])
    user_id = callback.from_user.id

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    text = await _build_status_menu_text(settings, account_id, s)

    try:
        await callback.message.edit_text(
            settings_text(text),
            reply_markup=StatusKeyboards.status_menu(account_id, settings, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise


async def _toggle_status(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    await StatusService.toggle_status(account_id)
    await callback.answer()

    callback = callback.model_copy(update={'data': f"{StatusKeyboards.PREFIX_STATUS}:{account_id}"})
    await _show_status_menu(callback, bot)


async def _toggle_in_welcome(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[2])
    await StatusService.toggle_in_welcome(account_id)
    await callback.answer()

    callback = callback.model_copy(update={'data': f"{StatusKeyboards.PREFIX_STATUS}:{account_id}"})
    await _show_status_menu(callback, bot)


async def _show_schedule_menu(callback: CallbackQuery):
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)

    await callback.message.edit_text(
        _build_schedule_text(settings),
        reply_markup=StatusKeyboards.schedule_menu(
            account_id,
            settings,
            s=get_strings(callback.from_user.id),
        ),
    )


def _build_schedule_text(settings) -> str:
    inside = settings.status_schedule_inside_text
    outside = settings.status_schedule_outside_text
    body = (
        f"Период: <code>{settings.status_schedule_start}</code> - "
        f"<code>{settings.status_schedule_end}</code>\n\n"
        "☀️ В интервале:\n"
        f"<blockquote><code>{escape(inside or 'Не настроено')}</code></blockquote>\n"
        "🌙 Вне интервала:\n"
        f"<blockquote><code>{escape(outside or 'Не настроено')}</code></blockquote>"
    )
    return settings_text(settings_screen("🕒 Расписание статуса", body))


async def _toggle_schedule(callback: CallbackQuery):
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    previous_status = resolve_status_text(settings)
    await SettingsService.update_setting(
        account_id,
        "status_schedule_enabled",
        not settings.status_schedule_enabled,
    )
    updated_settings = await SettingsService.get_or_create_settings(account_id)
    if previous_status != resolve_status_text(updated_settings):
        await StatusService.touch_status_timestamp(account_id)
    callback = callback.model_copy(
        update={"data": f"{StatusKeyboards.PREFIX_STATUS}:schedule:{account_id}"}
    )
    await _show_schedule_menu(callback)


async def _start_status_input(
    callback: CallbackQuery,
    state: FSMContext,
    target_state,
    title: str,
    *,
    return_to: str | None = None,
):
    account_id = int(callback.data.split(":")[2])
    await state.set_state(target_state)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
        "status_return_to": return_to,
    })
    await callback.message.edit_text(
        settings_text(title),
        reply_markup=StatusKeyboards.cancel_input(
            account_id,
            return_to=return_to,
            s=get_strings(callback.from_user.id),
        ),
        parse_mode="HTML",
    )


async def _start_edit_status(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    account_id = int(callback.data.split(":")[2])

    await state.set_state(StatusSG.waiting_status_text)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        s.status_text_prompt,
        reply_markup=StatusKeyboards.cancel_input(account_id, s=s),
    )


async def _show_quick_statuses(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    quick_list = await StatusService.get_quick_statuses(account_id)

    text = "⚡ Быстрые статусы"

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=StatusKeyboards.quick_statuses_menu(account_id, quick_list, settings.status_text, s=s),
    )


async def _show_quick_status_detail(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    token = parts[3]

    quick_list = await StatusService.get_quick_statuses(account_id)
    status = _quick_status_by_token(quick_list, token)
    if status is not None:
        settings = await SettingsService.get_or_create_settings(account_id)
        await callback.message.edit_text(
            settings_text(f"📌 Статус: <code>{escape(status)}</code>"),
            reply_markup=StatusKeyboards.quick_status_detail(
                account_id, token, settings.status_text == status, s=s
            ),
        )


async def _set_quick_status(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    token = parts[3]

    quick_list = await StatusService.get_quick_statuses(account_id)
    selected = _quick_status_by_token(quick_list, token)
    if selected is not None:
        settings = await SettingsService.get_or_create_settings(account_id)
        await StatusService.set_status(
            account_id, None if settings.status_text == selected else selected
        )
        callback = callback.model_copy(
            update={
                "data": (
                    f"{StatusKeyboards.PREFIX_STATUS}:quick_detail:"
                    f"{account_id}:{token}"
                )
            }
        )
        await _show_quick_status_detail(callback, bot)


async def _start_add_quick(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    account_id = int(callback.data.split(":")[2])

    await state.set_state(StatusSG.waiting_quick_status)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        s.status_text_prompt,
        reply_markup=StatusKeyboards.cancel_input(account_id, s=s),
    )


async def _start_edit_quick(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    token = parts[3]

    quick_list = await StatusService.get_quick_statuses(account_id)
    current_status = _quick_status_by_token(quick_list, token)
    if current_status is not None:
        await state.set_state(StatusSG.waiting_edit_quick_status)
        await state.update_data({
            StateData.SETTINGS_ACCOUNT_ID: account_id,
            StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
            "quick_token": token,
            "quick_original_text": current_status,
        })
        await callback.message.edit_text(
            settings_text(f"✏️ Редактировать статус\n\n"
            f"Текущий текст:\n<blockquote><code>{escape(current_status)}</code></blockquote>"),
            reply_markup=StatusKeyboards.cancel_input(
                account_id, quick_token=token, s=s
            ),
        )


async def _delete_quick_status(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    token = parts[3]

    quick_list = await StatusService.get_quick_statuses(account_id)
    selected = _quick_status_by_token(quick_list, token)
    if selected is not None:
        await StatusService.remove_quick_status_value(account_id, selected)
        await callback.answer(s.status_deleted, show_alert=True)
    callback = callback.model_copy(update={'data': f"{StatusKeyboards.PREFIX_STATUS}:quick:{account_id}"})
    await _show_quick_statuses(callback, bot)


async def _handle_text(message: Message, bot: Bot, state: FSMContext):
    s = get_strings(message.from_user.id)
    user_id = message.from_user.id
    current_state = await state.get_state()
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)

    if not account_id:
        await state.clear()
        return

    text = (message.text or "").strip()
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    return_to = data.get("status_return_to")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if len(text) > 200:
        quick_token = (
            data.get("quick_token")
            if current_state == StatusSG.waiting_edit_quick_status.state
            else None
        )
        if prompt_msg_id:
            await bot.edit_message_text(
                "❌ Статус длиннее 200 символов. Сократите его.",
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=StatusKeyboards.cancel_input(
                    account_id,
                    quick_token=quick_token,
                    return_to=return_to,
                    s=s,
                ),
            )
        else:
            await message.answer("❌ Статус длиннее 200 символов. Сократите его.")
        return

    if current_state == StatusSG.waiting_status_command.state:
        command = " ".join(text.split())
        if not command or len(command) > 64:
            if prompt_msg_id:
                await bot.edit_message_text(
                    settings_text("❌ Неверный формат команды."),
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=StatusKeyboards.cancel_input(account_id, s=s),
                )
            return
        commands = await SettingsService.get_chat_commands(account_id)
        normalized_command = " ".join(command.lower().split())
        if any(
            " ".join((item.command or "").lower().split()) == normalized_command
            for item in commands
        ):
            if prompt_msg_id:
                await bot.edit_message_text(
                    settings_text("❌ Такая команда уже есть в разделе «Мои команды»."),
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=StatusKeyboards.cancel_input(account_id, s=s),
                )
            return
        await SettingsService.update_setting(account_id, "status_command", command)
        await state.clear()
        settings = await SettingsService.get_or_create_settings(account_id)
        menu_text = await _build_status_menu_text(settings, account_id, s)
        keyboard = StatusKeyboards.status_menu(account_id, settings, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(
                settings_text(menu_text),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=keyboard,
            )
        else:
            await message.answer(menu_text, reply_markup=keyboard)
        return

    schedule_fields = {
        StatusSG.waiting_schedule_start.state: "status_schedule_start",
        StatusSG.waiting_schedule_end.state: "status_schedule_end",
        StatusSG.waiting_schedule_inside_text.state: "status_schedule_inside_text",
        StatusSG.waiting_schedule_outside_text.state: "status_schedule_outside_text",
    }
    if current_state in schedule_fields:
        field_name = schedule_fields[current_state]
        value = text
        if field_name in {"status_schedule_start", "status_schedule_end"}:
            try:
                value = datetime.strptime(text, "%H:%M").strftime("%H:%M")
            except ValueError:
                if prompt_msg_id:
                    await bot.edit_message_text(
                        settings_text("❌ Укажите время в формате <code>ЧЧ:ММ</code>."),
                        chat_id=message.chat.id,
                        message_id=prompt_msg_id,
                        reply_markup=StatusKeyboards.cancel_input(
                            account_id,
                            return_to="schedule",
                            s=s,
                        ),
                    )
                return
            settings = await SettingsService.get_or_create_settings(account_id)
            other = settings.status_schedule_end if field_name.endswith("start") else settings.status_schedule_start
            if value == other:
                if prompt_msg_id:
                    await bot.edit_message_text(
                        settings_error("Не удалось сохранить время", "Начало и конец периода не могут совпадать."),
                        chat_id=message.chat.id,
                        message_id=prompt_msg_id,
                        reply_markup=StatusKeyboards.cancel_input(account_id, return_to="schedule", s=s),
                    )
                return
        elif not value:
            if prompt_msg_id:
                await bot.edit_message_text(
                    settings_text("❌ Текст статуса не может быть пустым."),
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=StatusKeyboards.cancel_input(
                        account_id,
                        return_to="schedule",
                        s=s,
                    ),
                )
            return

        previous_settings = await SettingsService.get_or_create_settings(account_id)
        previous_status = resolve_status_text(previous_settings)
        await SettingsService.update_setting(account_id, field_name, value)
        await state.clear()
        settings = await SettingsService.get_or_create_settings(account_id)
        if previous_status != resolve_status_text(settings):
            await StatusService.touch_status_timestamp(account_id)
        keyboard = StatusKeyboards.schedule_menu(account_id, settings, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(
                _build_schedule_text(settings),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=keyboard,
            )
        else:
            await message.answer(_build_schedule_text(settings), reply_markup=keyboard)
        return

    if current_state == StatusSG.waiting_status_text.state:
        await StatusService.set_status(account_id, text)
        await state.clear()

        settings = await SettingsService.get_or_create_settings(account_id)
        account = await AccountService.get_account_by_id(account_id, user_id)
        if account:
            msg_text = (
                f"🚦 Статус продавца\n\n"
                f"⌨️ Команда: <code>{escape(status_command_for(settings))}</code>\n\n"
                f"🔹 Текущий статус:\n<blockquote><code>{escape(text)}</code></blockquote>\n"
                f"├ Установлен: <code>только что</code>\n"
                f"└ Последнее действие: <code>нет данных</code>"
            )
            kb = StatusKeyboards.status_menu(account_id, settings, s=s)
            if prompt_msg_id:
                await bot.edit_message_text(settings_text(msg_text), chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=kb,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            else:
                await message.answer(msg_text, reply_markup=kb,
                                     link_preview_options=LinkPreviewOptions(is_disabled=True))

    elif current_state == StatusSG.waiting_quick_status.state:
        await StatusService.add_quick_status(account_id, text)
        await state.clear()

        settings = await SettingsService.get_or_create_settings(account_id)
        quick_list = await StatusService.get_quick_statuses(account_id)
        quick_text = "⚡ Быстрые статусы"
        kb = StatusKeyboards.quick_statuses_menu(account_id, quick_list, settings.status_text, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(quick_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
        else:
            await message.answer(s.status_saved)
            await message.answer(quick_text, reply_markup=kb)

    elif current_state == StatusSG.waiting_edit_quick_status.state:
        original_text = data.get("quick_original_text")
        edited = False
        if original_text is not None:
            edited = await StatusService.edit_quick_status_value(
                account_id,
                original_text,
                text,
            )
        await state.clear()

        settings = await SettingsService.get_or_create_settings(account_id)
        quick_list = await StatusService.get_quick_statuses(account_id)
        if not edited or text not in quick_list:
            quick_text = "⚡ Быстрые статусы"
            kb = StatusKeyboards.quick_statuses_menu(
                account_id, quick_list, settings.status_text, s=s
            )
        else:
            edited_status = text
            edited_token = quick_status_token(edited_status)
            quick_text = settings_text(
                f"📌 Статус: <code>{escape(edited_status)}</code>"
            )
            kb = StatusKeyboards.quick_status_detail(
                account_id,
                edited_token,
                settings.status_text == edited_status,
                s=s,
            )
        if prompt_msg_id:
            await bot.edit_message_text(
                quick_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=kb,
            )
        else:
            await message.answer(quick_text, reply_markup=kb)


def _format_time_diff(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} сек."
    elif seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} мин."
    elif seconds < 86400:
        hours = seconds // 3600
        return f"{hours} ч."
    else:
        days = seconds // 86400
        return f"{days} дн."
