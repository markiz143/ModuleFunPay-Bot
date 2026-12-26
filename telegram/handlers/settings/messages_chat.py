import asyncio
import logging

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from database.default_messages import (
    DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
    DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
    DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
    DEFAULT_WELCOME_MESSAGE_TEMPLATE,
)
from database.models import (
    AutoResponderRule,
    ChatCommand,
    MessageTemplate,
    ReviewChatMessageTemplate,
)
from services.account_service import AccountService
from services.settings_service import SettingsService
from services.status_service import status_command_for
from telegram.keyboards.settings_messages_kb import MessagesKeyboards
from telegram.handlers.settings.ui import (
    settings_error,
    settings_screen,
    settings_text,
    show_settings_message_loading,
)
from telegram.locales import get_strings
from telegram.states import (
    AutoResponderSG, ChatCommandSG, OfflineSG, TemplateSG, WelcomeSG,
    ReviewChatSG, ConfirmationChatSG, StateData
)
from database.session import get_session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger("handlers.settings.messages")

router = Router()

MAX_KEYWORDS = 1000
MAX_TEMPLATE_NAME = 100  # the database column


def _has_custom_standard_template(value: str | None, default: str, *media) -> bool:
    return (value or default) != default or any(bool(item) for item in media)


async def _reset_standard_message_template(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    *,
    field: str,
    default: str,
    prefix: str,
    show_menu,
    media_fields: tuple[str, ...] = (),
) -> None:
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.update_setting(account_id, field, default)
    for media_field in media_fields:
        await SettingsService.update_setting(account_id, media_field, None)
    callback = callback.model_copy(update={"data": f"{prefix}:{account_id}"})
    await show_menu(callback, bot, state)


def _normalize_command_name(value: str) -> str:
    return " ".join(value.strip().split())


def _command_name_error(value: str) -> str | None:
    normalized = _normalize_command_name(value)
    if not normalized:
        return "Команда не может быть пустой."
    if len(normalized) > 100:
        return "Команда не должна быть длиннее 100 символов."
    return None


async def _template_name_is_long(message: Message, name: str) -> bool:
    if len(name) <= MAX_TEMPLATE_NAME:
        return False
    await message.answer(f"❌ Слишком длинное название: {len(name)} симв., можно до {MAX_TEMPLATE_NAME}. Сократите его.")
    return True


async def _duplicate_named_entry(
    model,
    account_id: int,
    field,
    value: str,
    *,
    exclude_id: int | None = None,
) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return False
    conditions = [
        model.account_id == account_id,
        func.lower(func.trim(field)) == normalized,
    ]
    if exclude_id is not None:
        conditions.append(model.id != exclude_id)
    async with get_session() as session:
        result = await session.execute(
            select(model.id).where(*conditions).limit(1)
        )
        return result.scalar_one_or_none() is not None


def _account_link(account) -> str:
    if account.funpay_user_id:
        url = f"https://funpay.com/users/{account.funpay_user_id}/"
        return f'<a href="{url}">{account.username}</a>'
    return account.username


def _chat_variables(
    *,
    include_order: bool = True,
    include_stars: bool = False,
    include_offline_period: bool = False,
    include_message: bool = False,
    include_chat: bool = False,
    include_command: bool = False,
) -> str:
    rows = [
        ("$date", "дата ДД.ММ.ГГГГ"),
        ("$date_text", "дата 1 января"),
        ("$full_date_text", "1 января 2001 года"),
        ("$time", "время ЧЧ:ММ"),
        ("$full_time", "время ЧЧ:ММ:СС"),
        ("$username", "ник покупателя"),
        ("$my_name", "ваш ник"),
    ]
    if include_message:
        rows.append(("$message_text", "текст сообщения"))
    if include_chat:
        rows.extend([
            ("$chat_id", "ID чата"),
            ("$chat_name", "название чата"),
            ("$chat_link", "ссылка на чат"),
        ])
    if include_command:
        rows.append(("$command", "команда покупателя"))
    if include_order:
        rows.extend([
            ("$order_id", "ID заказа"),
            ("$order_link", "ссылка на заказ"),
            ("$order_title", "название заказа"),
            ("$game", "игра"),
            ("$amount", "сумма"),
        ])
    if include_stars:
        rows.append(("$stars", "количество звёзд"))
    if include_offline_period:
        rows.extend([
            ("$offline_start", "начало офлайн-режима"),
            ("$offline_end", "окончание офлайн-режима"),
        ])
    return "Переменные:\n" + "\n".join(
        f"• <code>{name}</code> — {description}"
        for name, description in rows
    )


def _parse_random_range(raw: str, *, minimum: int = 0, maximum: int = 300) -> tuple[int, int]:
    normalized = raw.strip().replace("—", "-").replace("–", "-")
    for separator in ("-", ",", ";", " "):
        parts = [part.strip() for part in normalized.split(separator) if part.strip()]
        if len(parts) == 2:
            start, end = map(int, parts)
            if minimum <= start < end <= maximum:
                return start, end
            break
    raise ValueError


def _rule_detail_content(rule) -> str:
    text = (
        "📝 Правило автоответчика\n\n"
        f"Ключевые слова:\n<code>{_escape(rule.keywords)}</code>\n\n"
        f"<blockquote>Ответ:\n<code>{_escape(rule.response_text)}</code>"
    )
    if rule.image_id:
        text += "\n\n📷 Изображение"
    return settings_text(text + "</blockquote>")


def _command_detail_content(command) -> str:
    text = (
        f"📝 Команда: <code>{_escape(command.command)}</code>\n\n"
        f"<blockquote>Ответ:\n<code>{_escape(command.response_text)}</code>"
    )
    if command.image_id:
        text += "\n\n📷 Изображение"
    text += "</blockquote>"
    if command.notify_text:
        text += (
            "\n\nТекст уведомления:\n"
            f"<blockquote><code>{_escape(command.notify_text)}</code></blockquote>"
        )
    return settings_text(text)


def _offline_content(settings) -> str:
    template = settings.offline_message_template or DEFAULT_OFFLINE_MESSAGE_TEMPLATE
    text = (
        "🌙 Оффлайн-сообщение\n\n"
        f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code>"
    )
    if settings.offline_message_image_id:
        text += "\n\n📷 Изображение"
    return settings_text(text + "</blockquote>")


def _review_content(settings) -> str:
    template = (
        settings.review_chat_message_template
        or DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE
    )
    text = (
        "⭐ Автоответ на отзыв\n\n"
        f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code>"
    )
    if settings.review_chat_message_image_id:
        text += "\n\n📷 Изображение"
    return settings_text(text + "</blockquote>")


def _confirmation_content(settings) -> str:
    template = (
        settings.confirmation_chat_message_template
        or DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE
    )
    text = (
        "✅ Автоответ на подтверждение\n\n"
        f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code>"
    )
    if settings.confirmation_chat_message_image_id:
        text += "\n\n📷 Изображение"
    return settings_text(text + "</blockquote>")


def _message_template_content(template) -> str:
    return settings_text(
        "📋 Заготовка сообщения\n\n"
        f"📝 Название: <code>{_escape(template.name)}</code>\n\n"
        f"<blockquote>Текст:\n<code>{_escape(template.text)}</code></blockquote>"
    )


async def _edit_prompt(
    bot: Bot,
    message: Message,
    prompt_message_id: int | None,
    text: str,
    reply_markup,
    *,
    parse_mode: str | None = "HTML",
) -> bool:
    if not prompt_message_id:
        return False
    try:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return True
    except Exception:
        logger.exception("Could not restore Messages & Chat prompt")
        return False


async def _upload_photo_to_funpay(message: Message, bot: Bot, account_id: int, user_id: int) -> tuple[int | None, str | None]:
    if not message.photo:
        return None, None

    loading_chat_id, loading_message_id = await show_settings_message_loading(
        message,
        bot=bot,
    )
    try:
        photo = message.photo[-1]
        telegram_file_id = photo.file_id
        file_info = await bot.get_file(telegram_file_id)
        downloaded_file = await bot.download_file(file_info.file_path)

        account = await AccountService.get_account_by_id(account_id, user_id)
        if not account:
            return None, None

        from funpay_api.account import Account as FunPayAccount, parse_proxy
        from services.encryption_service import get_encryption_service

        # Ключ может лежать в secret_store: читать только через сервис шифрования.
        enc = get_encryption_service()
        golden_key = enc.decrypt(account.golden_key_encrypted)
        proxy = parse_proxy(enc.decrypt(account.proxy_encrypted)) if account.proxy_encrypted else None

        fp_account = FunPayAccount(golden_key, proxy=proxy)
        await asyncio.to_thread(fp_account.get)
        image_id = await asyncio.to_thread(
            fp_account.upload_image,
            downloaded_file,
            type_="chat",
        )
        logger.info(f"Uploaded image to FunPay, image_id={image_id}, telegram_file_id={telegram_file_id}")
        return image_id, telegram_file_id
    except Exception as e:
        logger.error(f"Ошибка загрузки фото на FunPay: {e}")
        raise
    finally:
        try:
            await bot.delete_message(loading_chat_id, loading_message_id)
        except Exception:
            pass


async def _cleanup_input(message: Message, bot: Bot, state: FSMContext) -> int | None:
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    data = await state.get_data()
    return data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MC + ":") and d.count(":") == 1))
async def handle_messages_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_messages_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":") and d.count(":") == 1))
async def handle_welcome(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_welcome(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":toggle:")))
async def handle_wm_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_welcome(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":edit:")))
async def handle_wm_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_welcome(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":reset:")))
async def handle_wm_reset(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_message_template(
        callback, bot, state,
        field="welcome_message_template",
        default=DEFAULT_WELCOME_MESSAGE_TEMPLATE,
        prefix=MessagesKeyboards.PREFIX_WM,
        show_menu=_show_welcome,
        media_fields=("welcome_message_image_id", "welcome_message_telegram_file_id"),
    )


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":delay:") and "delay_" not in d))
async def handle_wm_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_welcome_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":delay_set:")))
async def handle_wm_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_welcome_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":delay_custom:")))
async def handle_wm_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_welcome_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":delay_random:")))
async def handle_wm_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_welcome_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":cooldown:") and "cooldown_" not in d))
async def handle_wm_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_welcome_cooldown(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":cooldown_set:")))
async def handle_wm_cooldown_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_welcome_cooldown(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":cooldown_custom:")))
async def handle_wm_cooldown_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_welcome_cooldown_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_WM + ":cooldown_random:")))
async def handle_wm_cooldown_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_welcome_cooldown_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":") and d.count(":") == 1))
async def handle_responder(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_responder(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":toggle:")))
async def handle_ar_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_responder(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rules:")))
async def handle_ar_rules(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rules_list(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule:") and "rule_" not in d))
async def handle_ar_rule(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rule_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":create:")))
async def handle_ar_create(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_create_rule(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":edit_kw:")))
async def handle_ar_edit_kw(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_rule_keywords(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":edit_resp:")))
async def handle_ar_edit_resp(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_rule_response(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_toggle:")))
async def handle_ar_rule_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_rule(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_delay:") and "delay_" not in d))
async def handle_ar_rule_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rule_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_delay_set:")))
async def handle_ar_rule_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_rule_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_delay_custom:")))
async def handle_ar_rule_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_rule_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_delay_random:")))
async def handle_ar_rule_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_rule_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_del_confirm:")))
async def handle_ar_rule_del_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rule_delete_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":rule_del:")))
async def handle_ar_rule_del(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_rule(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":delay:") and "delay_" not in d))
async def handle_ar_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_responder_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_AR + ":delay_set:")))
async def handle_ar_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_responder_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":") and d.count(":") == 1))
async def handle_commands(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_commands(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":toggle:")))
async def handle_cc_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_commands(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":list:")))
async def handle_cc_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_commands_list(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd:") and "cmd_" not in d))
async def handle_cc_cmd(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_command_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":create:")))
async def handle_cc_create(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_create_command(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":edit_name:")))
async def handle_cc_edit_name(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_command_name(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":edit_resp:")))
async def handle_cc_edit_resp(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_command_response(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_toggle:")))
async def handle_cc_cmd_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_command(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_delay:") and "delay_" not in d))
async def handle_cc_cmd_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_cmd_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_delay_set:")))
async def handle_cc_cmd_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_cmd_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_delay_custom:")))
async def handle_cc_cmd_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_cmd_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_delay_random:")))
async def handle_cc_cmd_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_cmd_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_notify:")))
async def handle_cc_cmd_notify(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_command_notify(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_notify_text:")))
async def handle_cc_cmd_notify_text(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_notify_text(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_notify_text_del_confirm:")))
async def handle_cc_cmd_notify_text_del_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_command_notify_text_delete_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_notify_text_del:")))
async def handle_cc_cmd_notify_text_del(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_command_notify_text(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_del_confirm:")))
async def handle_cc_cmd_del_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_command_delete_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CC + ":cmd_del:")))
async def handle_cc_cmd_del(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_command(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":") and d.count(":") == 1))
async def handle_offline(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_offline(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":toggle:")))
async def handle_om_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_offline(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":edit:")))
async def handle_om_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_offline(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":reset:")))
async def handle_om_reset(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_message_template(
        callback, bot, state,
        field="offline_message_template",
        default=DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
        prefix=MessagesKeyboards.PREFIX_OM,
        show_menu=_show_offline,
        media_fields=("offline_message_image_id", "offline_message_telegram_file_id"),
    )


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":time_start:")))
async def handle_om_time_start(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_time(callback, bot, state, "start")


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":time_end:")))
async def handle_om_time_end(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_time(callback, bot, state, "end")


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":delay:") and "delay_" not in d))
async def handle_om_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_offline_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":set_delay:")))
async def handle_om_set_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_offline_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":delay_custom:")))
async def handle_om_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":delay_random:")))
async def handle_om_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":toggle_exclusive:")))
async def handle_om_toggle_exclusive(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_offline_exclusive(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":cooldown:") and "cooldown_" not in d))
async def handle_om_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_offline_cooldown(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":cooldown_set:")))
async def handle_om_cooldown_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_offline_cooldown(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":cooldown_custom:")))
async def handle_om_cooldown_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_cooldown_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_OM + ":cooldown_random:")))
async def handle_om_cooldown_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_offline_cooldown_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":") and d.count(":") == 1))
async def handle_templates(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_templates(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":tmpl:") and "tmpl_" not in d))
async def handle_template_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_template_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":create:")))
async def handle_template_create(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_create_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":edit_name:")))
async def handle_template_edit_name(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_template_name(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":edit_text:")))
async def handle_template_edit_text(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_template_text(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":toggle:")))
async def handle_template_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":del_confirm:")))
async def handle_template_del_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_template_delete_confirm(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_MT + ":del:")))
async def handle_template_del(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":") and d.count(":") == 1))
async def handle_review_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_review_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":toggle:")))
async def handle_rcm_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_review_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":edit:")))
async def handle_rcm_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_review_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":reset:")))
async def handle_rcm_reset(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_message_template(
        callback, bot, state,
        field="review_chat_message_template",
        default=DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
        prefix=MessagesKeyboards.PREFIX_RCM,
        show_menu=_show_review_chat_message,
        media_fields=("review_chat_message_image_id", "review_chat_message_telegram_file_id"),
    )


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":delay:") and "delay_" not in d))
async def handle_rcm_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_review_chat_message_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":delay_set:")))
async def handle_rcm_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_review_chat_message_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":delay_custom:")))
async def handle_rcm_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_review_chat_message_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":delay_random:")))
async def handle_rcm_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_review_chat_message_delay_random(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":stars:") and "star:" not in d and "star_" not in d))
async def handle_rcm_stars_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rcm_stars_menu(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":star:") and "star_" not in d and "stars:" not in d))
async def handle_rcm_star_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_rcm_star_detail(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":star_edit:")))
async def handle_rcm_star_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_rcm_star_edit(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_RCM + ":star_del:")))
async def handle_rcm_star_del(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _delete_rcm_star_template(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":") and d.count(":") == 1))
async def handle_confirmation_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_confirmation_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":toggle:")))
async def handle_ccm_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_confirmation_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":edit:")))
async def handle_ccm_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_edit_confirmation_chat_message(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":reset:")))
async def handle_ccm_reset(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _reset_standard_message_template(
        callback, bot, state,
        field="confirmation_chat_message_template",
        default=DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
        prefix=MessagesKeyboards.PREFIX_CCM,
        show_menu=_show_confirmation_chat_message,
        media_fields=(
            "confirmation_chat_message_image_id",
            "confirmation_chat_message_telegram_file_id",
        ),
    )


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":delay:") and "delay_" not in d))
async def handle_ccm_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_confirmation_chat_message_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":delay_set:")))
async def handle_ccm_delay_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _set_confirmation_chat_message_delay(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":delay_custom:")))
async def handle_ccm_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_confirmation_chat_message_delay_custom(callback, bot, state)


@router.callback_query(F.data.func(lambda d: d.startswith(MessagesKeyboards.PREFIX_CCM + ":delay_random:")))
async def handle_ccm_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_confirmation_chat_message_delay_random(callback, bot, state)


@router.message(WelcomeSG.waiting_template)
async def handle_welcome_template(message: Message, bot: Bot, state: FSMContext):
    await _process_welcome_template(message, bot, state)


@router.message(WelcomeSG.waiting_delay_custom)
async def handle_welcome_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_welcome_delay_custom(message, bot, state)


@router.message(WelcomeSG.waiting_delay_random)
async def handle_welcome_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_welcome_delay_random(message, bot, state)


@router.message(WelcomeSG.waiting_cooldown_custom)
async def handle_welcome_cooldown_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_welcome_cooldown_custom(message, bot, state)


@router.message(WelcomeSG.waiting_cooldown_random)
async def handle_welcome_cooldown_random(message: Message, bot: Bot, state: FSMContext):
    await _process_welcome_cooldown_random(message, bot, state)


@router.message(AutoResponderSG.waiting_rule_keywords)
async def handle_rule_keywords(message: Message, bot: Bot, state: FSMContext):
    await _process_rule_keywords(message, bot, state)


@router.message(AutoResponderSG.waiting_rule_response)
async def handle_rule_response(message: Message, bot: Bot, state: FSMContext):
    await _process_rule_response(message, bot, state)


@router.message(AutoResponderSG.waiting_edit_keywords)
async def handle_edit_keywords(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_keywords(message, bot, state)


@router.message(AutoResponderSG.waiting_edit_response)
async def handle_edit_response(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_response(message, bot, state)


@router.message(AutoResponderSG.waiting_rule_delay_custom)
async def handle_rule_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_rule_delay_custom(message, bot, state)


@router.message(AutoResponderSG.waiting_rule_delay_random)
async def handle_rule_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_rule_delay_random(message, bot, state)


@router.message(ChatCommandSG.waiting_cmd_name)
async def handle_cmd_name(message: Message, bot: Bot, state: FSMContext):
    await _process_cmd_name(message, bot, state)


@router.message(ChatCommandSG.waiting_cmd_response)
async def handle_cmd_response(message: Message, bot: Bot, state: FSMContext):
    await _process_cmd_response(message, bot, state)


@router.message(ChatCommandSG.waiting_edit_cmd_name)
async def handle_edit_cmd_name(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_cmd_name(message, bot, state)


@router.message(ChatCommandSG.waiting_edit_cmd_response)
async def handle_edit_cmd_response(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_cmd_response(message, bot, state)


@router.message(ChatCommandSG.waiting_cmd_delay_custom)
async def handle_cmd_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_cmd_delay_custom(message, bot, state)


@router.message(ChatCommandSG.waiting_cmd_delay_random)
async def handle_cmd_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_cmd_delay_random(message, bot, state)


@router.message(ChatCommandSG.waiting_cmd_notify_text)
async def handle_cmd_notify_text(message: Message, bot: Bot, state: FSMContext):
    await _process_cmd_notify_text(message, bot, state)


@router.message(OfflineSG.waiting_template)
async def handle_offline_template(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_template(message, bot, state)


@router.message(OfflineSG.waiting_time_start)
async def handle_offline_time_start(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_time(message, bot, state, "start")


@router.message(OfflineSG.waiting_time_end)
async def handle_offline_time_end(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_time(message, bot, state, "end")


@router.message(OfflineSG.waiting_delay_custom)
async def handle_offline_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_delay_custom(message, bot, state)


@router.message(OfflineSG.waiting_delay_random)
async def handle_offline_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_delay_random(message, bot, state)


@router.message(OfflineSG.waiting_cooldown_custom)
async def handle_offline_cooldown_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_cooldown_custom(message, bot, state)


@router.message(OfflineSG.waiting_cooldown_random)
async def handle_offline_cooldown_random(message: Message, bot: Bot, state: FSMContext):
    await _process_offline_cooldown_random(message, bot, state)


@router.message(TemplateSG.waiting_name)
async def handle_template_name(message: Message, bot: Bot, state: FSMContext):
    await _process_template_name(message, bot, state)


@router.message(TemplateSG.waiting_text)
async def handle_template_text(message: Message, bot: Bot, state: FSMContext):
    await _process_template_text(message, bot, state)


@router.message(TemplateSG.waiting_edit_name)
async def handle_edit_template_name(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_template_name(message, bot, state)


@router.message(TemplateSG.waiting_edit_text)
async def handle_edit_template_text(message: Message, bot: Bot, state: FSMContext):
    await _process_edit_template_text(message, bot, state)


@router.message(ReviewChatSG.waiting_template)
async def handle_review_chat_message_template(message: Message, bot: Bot, state: FSMContext):
    await _process_review_chat_message_template(message, bot, state)


@router.message(ReviewChatSG.waiting_delay_custom)
async def handle_review_chat_message_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_review_chat_message_delay_custom(message, bot, state)


@router.message(ReviewChatSG.waiting_delay_random)
async def handle_review_chat_message_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_review_chat_message_delay_random(message, bot, state)


@router.message(ReviewChatSG.waiting_star_template)
async def handle_rcm_star_template(message: Message, bot: Bot, state: FSMContext):
    await _process_rcm_star_template(message, bot, state)


@router.message(ConfirmationChatSG.waiting_template)
async def handle_confirmation_chat_message_template(message: Message, bot: Bot, state: FSMContext):
    await _process_confirmation_chat_message_template(message, bot, state)


@router.message(ConfirmationChatSG.waiting_delay_custom)
async def handle_confirmation_chat_message_delay_custom(message: Message, bot: Bot, state: FSMContext):
    await _process_confirmation_chat_message_delay_custom(message, bot, state)


@router.message(ConfirmationChatSG.waiting_delay_random)
async def handle_confirmation_chat_message_delay_random(message: Message, bot: Bot, state: FSMContext):
    await _process_confirmation_chat_message_delay_random(message, bot, state)


async def _show_messages_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    name = _account_link(account)

    await callback.message.edit_text(
        settings_screen(s.msg_menu_title),
        reply_markup=MessagesKeyboards.messages_menu(
            account_id,
            settings.welcome_message_enabled,
            settings.auto_responder_enabled,
            settings.chat_commands_enabled,
            settings.offline_message_enabled,
            settings.review_chat_message_enabled,
            settings.confirmation_chat_message_enabled,
            settings.status_enabled,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_welcome(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    cooldown = getattr(settings, "welcome_cooldown_hours", 0) or 0
    template = settings.welcome_message_template or DEFAULT_WELCOME_MESSAGE_TEMPLATE
    text = "👋 Приветственное сообщение\n\nТекущий шаблон:\n"

    if settings.welcome_message_image_id:
        text += "<blockquote>"
        if template:
            text += f"<code>{_escape(template)}</code>\n\n"
        text += f"📷 Картинка прикреплена (ID: {settings.welcome_message_image_id})</blockquote>"
    else:
        text += f"<blockquote><code>{_escape(template)}</code></blockquote>"

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=MessagesKeyboards.welcome_menu(
            account_id, settings.welcome_message_enabled,
            settings.welcome_message_delay, cooldown,
            getattr(settings, "welcome_message_delay_max", None),
            getattr(settings, "welcome_cooldown_hours_max", None),
            has_custom=_has_custom_standard_template(
                settings.welcome_message_template,
                DEFAULT_WELCOME_MESSAGE_TEMPLATE,
                settings.welcome_message_image_id,
                settings.welcome_message_telegram_file_id,
            ),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))
    await callback.answer()


async def _toggle_welcome(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    if (
        not settings.welcome_message_enabled
        and not settings.welcome_message_template
        and not settings.welcome_message_image_id
        and not settings.welcome_message_telegram_file_id
    ):
        await callback.answer(
            "Сначала добавьте текст или изображение приветственного сообщения.",
            show_alert=True,
        )
        return

    await SettingsService.toggle_setting(account_id, "welcome_message_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_WM}:{account_id}"})
    await _show_welcome(callback, bot, state)


async def _start_edit_welcome(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.welcome_message_template or DEFAULT_WELCOME_MESSAGE_TEMPLATE
    await state.set_state(WelcomeSG.waiting_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "✏️ Изменить шаблон\n\n"
            f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code></blockquote>\n\n"
            f"{_chat_variables(include_order=False, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.welcome_edit_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_welcome_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    text = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    await SettingsService.update_setting(account_id, "welcome_message_template", text)
    await SettingsService.update_setting(account_id, "welcome_message_image_id", image_id)
    await SettingsService.update_setting(account_id, "welcome_message_telegram_file_id", telegram_file_id)
    await state.clear()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    from services.account_service import AccountService
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await bot.send_message(user_id, s.err_account_not_found)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.welcome_message_template or DEFAULT_WELCOME_MESSAGE_TEMPLATE
    text = (
        "👋 Приветственное сообщение\n\n"
        f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code>"
    )
    if settings.welcome_message_image_id:
        text += "\n\n📷 Изображение"
    text += "</blockquote>"

    kb = MessagesKeyboards.welcome_menu(
        account_id, settings.welcome_message_enabled,
        settings.welcome_message_delay,
        getattr(settings, "welcome_cooldown_hours", 0) or 0,
        getattr(settings, "welcome_message_delay_max", None),
        getattr(settings, "welcome_cooldown_hours_max", None),
        has_custom=_has_custom_standard_template(
            settings.welcome_message_template,
            DEFAULT_WELCOME_MESSAGE_TEMPLATE,
            settings.welcome_message_image_id,
            settings.welcome_message_telegram_file_id,
        ),
        s=s,
    )

    if not await _edit_prompt(bot, message, prompt_msg_id, settings_text(text), kb):
        await bot.send_message(
            user_id, settings_text(text), reply_markup=kb,
            parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
        )


async def _show_welcome_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.welcome_delay(
            account_id,
            settings.welcome_message_delay or 0,
            getattr(settings, "welcome_message_delay_max", None),
            s=s,
        ),
    )
    await callback.answer()


async def _set_welcome_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    seconds = int(parts[3])
    await SettingsService.update_setting(account_id, "welcome_message_delay", seconds)
    await SettingsService.update_setting(account_id, "welcome_message_delay_max", None)
    settings = await SettingsService.get_or_create_settings(account_id)
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.welcome_delay(
            account_id,
            settings.welcome_message_delay or 0,
            None,
            s=s,
        ),
    )
    await callback.answer()


async def _start_welcome_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(WelcomeSG.waiting_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("⏱️ Указать свою задержку\n\nВведите значение в секундах, от <code>0</code> до <code>300</code>."),
        reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_welcome_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        seconds = int(message.text.strip())
        if not 0 <= seconds <= 300:
            raise ValueError
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>0</code> до <code>300</code>\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return
    await SettingsService.update_setting(account_id, "welcome_message_delay", seconds)
    await SettingsService.update_setting(account_id, "welcome_message_delay_max", None)
    await state.clear()
    s = get_strings(user_id)
    menu_text = settings_text("⏱️ Задержка")
    if prompt_msg_id:
        if await _edit_prompt(
            bot, message, prompt_msg_id, menu_text,
            MessagesKeyboards.welcome_delay(account_id, seconds, None, s=s),
        ):
            return
    await bot.send_message(
        user_id, menu_text,
        reply_markup=MessagesKeyboards.welcome_delay(account_id, seconds, None, s=s),
    )


async def _start_welcome_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(WelcomeSG.waiting_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайная задержка\n\nВведите диапазон в секундах, например: <code>3-10</code>."),
        reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_welcome_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", maximum=300)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>."),
            MessagesKeyboards.welcome_delay_cancel(account_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_setting(account_id, "welcome_message_delay", start)
    await SettingsService.update_setting(account_id, "welcome_message_delay_max", end)
    await state.clear()
    s = get_strings(user_id)
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Задержка"),
        MessagesKeyboards.welcome_delay(account_id, start, end, s=s),
    )


async def _show_welcome_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    current = getattr(settings, "welcome_cooldown_hours", 0) or 0
    await callback.message.edit_text(
        settings_text("⏱️ Перерыв"),
        reply_markup=MessagesKeyboards.welcome_cooldown(
            account_id,
            current,
            getattr(settings, "welcome_cooldown_hours_max", None),
            s=s,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_welcome_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    hours = int(parts[3])
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours", hours)
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours_max", None)
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        settings_text("⏱️ Перерыв"),
        reply_markup=MessagesKeyboards.welcome_cooldown(account_id, hours, None, s=s),
    )
    await callback.answer()


async def _start_welcome_cooldown_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(WelcomeSG.waiting_cooldown_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("⏰ Указать свой cooldown\n\nВведите количество часов от <code>1</code> до <code>720</code>."),
        reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_welcome_cooldown_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        hours = int(message.text.strip())
        if hours < 1 or hours > 720:
            raise ValueError
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>1</code> до <code>720</code>.\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>1</code> до <code>720</code>.")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>1</code> до <code>720</code>.")
        return
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours", hours)
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours_max", None)
    await state.clear()
    s = get_strings(user_id)
    if await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Перерыв"),
        MessagesKeyboards.welcome_cooldown(account_id, hours, None, s=s),
    ):
        return
    await bot.send_message(
        user_id, settings_text("⏱️ Перерыв"),
        reply_markup=MessagesKeyboards.welcome_cooldown(account_id, hours, None, s=s),
    )


async def _start_welcome_cooldown_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(WelcomeSG.waiting_cooldown_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайный cooldown\n\nВведите диапазон в часах, например: <code>3-12</code>."),
        reply_markup=MessagesKeyboards.welcome_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_welcome_cooldown_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", minimum=1, maximum=720)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон в часах, например: <code>3-12</code>."),
            MessagesKeyboards.welcome_delay_cancel(account_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours", start)
    await SettingsService.update_setting(account_id, "welcome_cooldown_hours_max", end)
    await state.clear()
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Перерыв"),
        MessagesKeyboards.welcome_cooldown(
            account_id, start, end, s=get_strings(user_id)
        ),
    )


async def _show_responder(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    rules = await SettingsService.get_responder_rules(account_id)
    text = "🤖 Автоответчик"

    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.responder_menu(
            account_id, settings.auto_responder_enabled,
            len(rules),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_responder(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.auto_responder_enabled:
        async with get_session() as session:
            result = await session.execute(
                select(AutoResponderRule.id).where(
                    AutoResponderRule.account_id == account_id,
                    AutoResponderRule.is_active.is_(True),
                ).limit(1)
            )
            if result.scalar_one_or_none() is None:
                await callback.answer(
                    "Сначала добавьте и включите хотя бы одно правило автоответчика.",
                    show_alert=True,
                )
                return

    await SettingsService.toggle_setting(account_id, "auto_responder_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_AR}:{account_id}"})
    await _show_responder(callback, bot, state)


async def _show_rules_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    rules = await SettingsService.get_responder_rules(account_id)

    await callback.message.edit_text(
        settings_text("📝 Мои правила"),
        reply_markup=MessagesKeyboards.rules_list(account_id, rules, s=s),
    )
    await callback.answer()


async def _show_rule_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])

    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if not rule:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    delay = rule.response_delay or 0

    await callback.message.edit_text(
        _rule_detail_content(rule),
        reply_markup=MessagesKeyboards.rule_detail(
            account_id, rule_id, rule.is_active, delay,
            getattr(rule, "response_delay_max", None), s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))

    await callback.answer()


async def _start_create_rule(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(AutoResponderSG.waiting_rule_keywords)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "🔑 Введите ключевые слова\n\n"
            "Вы можете ввести ключевые слова <code>через запятую</code> "
            "или <code>с новой строки</code>."
        ),
        reply_markup=MessagesKeyboards.rule_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_rule_keywords(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    keywords = message.text.strip()
    if len(keywords) > MAX_KEYWORDS:
        await message.answer(f"❌ Слишком длинный список: {len(keywords)} симв., можно до {MAX_KEYWORDS}. Сократите его.")
        return
    if await _duplicate_named_entry(
        AutoResponderRule,
        account_id,
        AutoResponderRule.keywords,
        keywords,
    ):
        await message.answer(
            "Правило с такими ключевыми словами уже существует."
        )
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    step2_text = settings_text(
        f"💬 Введите текст ответа\n\n"
        f"{_chat_variables(include_order=False, include_message=True, include_chat=True)}"
    )
    step2_kb = MessagesKeyboards.rule_step2_cancel(account_id, s=s)

    next_msg_id = prompt_msg_id
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                step2_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=step2_kb, parse_mode="HTML")
        except Exception:
            sent_msg = await bot.send_message(
                user_id, step2_text,
                reply_markup=step2_kb, parse_mode="HTML",
            )
            next_msg_id = sent_msg.message_id
    else:
        sent_msg = await bot.send_message(
            user_id, step2_text,
            reply_markup=step2_kb, parse_mode="HTML",
        )
        next_msg_id = sent_msg.message_id

    await state.set_state(AutoResponderSG.waiting_rule_response)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: next_msg_id,
        "keywords": keywords,
    })


async def _process_rule_response(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    keywords = state_data.get("keywords")
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not keywords:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    response = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        await SettingsService.add_responder_rule(
            account_id,
            keywords,
            response,
            image_id,
            telegram_file_id,
        )
    except IntegrityError:
        await bot.send_message(
            user_id,
            "Правило с такими ключевыми словами уже существует.",
        )
        return
    await state.clear()
    rules = await SettingsService.get_responder_rules(account_id)
    kb = MessagesKeyboards.rules_list(account_id, rules, s=s)
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                settings_text("📝 Мои правила"), chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=kb,
            )
            return
        except Exception:
            pass
    await bot.send_message(user_id, settings_text("📝 Мои правила"), reply_markup=kb)


async def _start_edit_rule_keywords(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if not rule:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await state.set_state(AutoResponderSG.waiting_edit_keywords)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_RULE_ID: rule_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "🔑 Ключевые слова\n\n"
            "Текущие ключевые слова:\n"
            f"<blockquote><code>{_escape(rule.keywords)}</code></blockquote>\n\n"
            "Вы можете ввести ключевые слова <code>через запятую</code> "
            "или <code>с новой строки</code>."
        ),
        reply_markup=MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_edit_keywords(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    rule_id = state_data.get(StateData.SETTINGS_RULE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not rule_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    keywords = message.text.strip()
    if len(keywords) > MAX_KEYWORDS:
        await message.answer(f"❌ Слишком длинный список: {len(keywords)} симв., можно до {MAX_KEYWORDS}. Сократите его.")
        return
    if await _duplicate_named_entry(
        AutoResponderRule,
        account_id,
        AutoResponderRule.keywords,
        keywords,
        exclude_id=rule_id,
    ):
        await message.answer(
            "Правило с такими ключевыми словами уже существует."
        )
        return
    try:
        await SettingsService.update_responder_rule_keywords(rule_id, keywords)
    except IntegrityError:
        await message.answer(
            "Правило с такими ключевыми словами уже существует."
        )
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    await state.clear()
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if rule and account_id:
        kb = MessagesKeyboards.rule_detail(
            account_id, rule_id, rule.is_active, rule.response_delay or 0,
            getattr(rule, "response_delay_max", None), s=s,
        )
        if await _edit_prompt(bot, message, prompt_msg_id, _rule_detail_content(rule), kb):
            return
        await bot.send_message(
            user_id, _rule_detail_content(rule), reply_markup=kb, parse_mode="HTML"
        )


async def _start_edit_rule_response(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if not rule:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await state.set_state(AutoResponderSG.waiting_edit_response)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_RULE_ID: rule_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "💬 Текст ответа\n\n"
            "Текущий ответ:\n"
            f"<blockquote><code>{_escape(rule.response_text)}</code></blockquote>\n\n"
            f"{_chat_variables(include_order=False, include_message=True, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_edit_response(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    rule_id = state_data.get(StateData.SETTINGS_RULE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not rule_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    response = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    await SettingsService.update_responder_rule_response(rule_id, response, image_id, telegram_file_id)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    await state.clear()
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if rule and account_id:
        kb = MessagesKeyboards.rule_detail(
            account_id, rule_id, rule.is_active, rule.response_delay or 0,
            getattr(rule, "response_delay_max", None), s=s,
        )
        if await _edit_prompt(bot, message, prompt_msg_id, _rule_detail_content(rule), kb):
            return
        await bot.send_message(
            user_id, _rule_detail_content(rule), reply_markup=kb, parse_mode="HTML"
        )


async def _toggle_rule(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    await SettingsService.toggle_responder_rule(rule_id)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_AR}:rule:{account_id}:{rule_id}"})
    await _show_rule_detail(callback, bot, state)


async def _show_rule_delete_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    kw = rule.keywords if rule else "—"
    await callback.message.edit_text(
        settings_text(
            "⚠️ Удаление правила\n\n"
            "Вы действительно хотите удалить данное правило?\n"
            "Это действие нельзя отменить."
        ),
        reply_markup=MessagesKeyboards.rule_delete_confirm(account_id, rule_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_rule(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    await SettingsService.delete_responder_rule(rule_id)
    await callback.answer(s.ar_rule_deleted)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_AR}:{account_id}"})
    await _show_responder(callback, bot, state)


async def _show_responder_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await callback.message.edit_text(
        "⏱️ Задержка перед ответом",
        reply_markup=MessagesKeyboards.responder_delay(account_id, s=s),
    )
    await callback.answer()


async def _set_responder_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    seconds = int(parts[3])
    await SettingsService.update_setting(account_id, "auto_responder_delay", seconds)
    s = get_strings(callback.from_user.id)
    await callback.answer(s.welcome_delay_saved.format(delay=seconds))
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_AR}:{account_id}"})
    await _show_responder(callback, bot, state)


async def _show_commands(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    commands = await SettingsService.get_chat_commands(account_id)
    text = "⌨️ Команды в чате"

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=MessagesKeyboards.commands_menu(
            account_id, settings.chat_commands_enabled, len(commands),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))
    await callback.answer()


async def _toggle_commands(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.chat_commands_enabled:
        async with get_session() as session:
            result = await session.execute(
                select(ChatCommand.id).where(
                    ChatCommand.account_id == account_id,
                    ChatCommand.is_active.is_(True),
                ).limit(1)
            )
            if result.scalar_one_or_none() is None:
                await callback.answer(
                    "Сначала добавьте и включите хотя бы одну команду.",
                    show_alert=True,
                )
                return

    await SettingsService.toggle_setting(account_id, "chat_commands_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_CC}:{account_id}"})
    await _show_commands(callback, bot, state)


async def _show_commands_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    commands = await SettingsService.get_chat_commands(account_id)
    await callback.message.edit_text(
        settings_text("⌨️ Мои команды"),
        reply_markup=MessagesKeyboards.commands_list(account_id, commands, s=s),
    )
    await callback.answer()


async def _show_command_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    if not cmd:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    delay = cmd.response_delay or 0

    await callback.message.edit_text(
        _command_detail_content(cmd),
        reply_markup=MessagesKeyboards.command_detail(
            account_id, cmd_id, cmd.is_active, cmd.notify_on_use, delay,
            getattr(cmd, "response_delay_max", None), bool(cmd.notify_text), s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))

    await callback.answer()


async def _start_create_command(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(ChatCommandSG.waiting_cmd_name)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("📝 Введите команду"),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_cmd_name(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    cmd_name = _normalize_command_name(message.text or "")
    command_error = _command_name_error(cmd_name)
    if command_error:
        await message.answer(settings_error("Команда не сохранена", command_error))
        return
    settings = await SettingsService.get_or_create_settings(account_id)
    if cmd_name.lower() == status_command_for(settings):
        await message.answer(
            settings_error(
                "Команда не сохранена",
                "Эта команда используется статусом продавца.",
            )
        )
        return
    if await _duplicate_named_entry(
        ChatCommand,
        account_id,
        ChatCommand.command,
        cmd_name,
    ):
        await message.answer("Такая команда уже существует.")
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    step2_text = settings_text(
        f"💬 Введите текст ответа\n\n"
        f"{_chat_variables(include_order=False, include_message=True, include_chat=True)}"
    )
    step2_kb = MessagesKeyboards.command_step2_cancel(account_id, s=s)

    next_msg_id = prompt_msg_id
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                step2_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=step2_kb, parse_mode="HTML")
        except Exception:
            sent_msg = await bot.send_message(
                user_id, step2_text,
                reply_markup=step2_kb, parse_mode="HTML",
            )
            next_msg_id = sent_msg.message_id
    else:
        sent_msg = await bot.send_message(
            user_id, step2_text,
            reply_markup=step2_kb, parse_mode="HTML",
        )
        next_msg_id = sent_msg.message_id

    await state.set_state(ChatCommandSG.waiting_cmd_response)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: next_msg_id,
        "cmd_name": cmd_name,
    })


async def _process_cmd_response(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_name = state_data.get("cmd_name")
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not cmd_name:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    response = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        await SettingsService.add_chat_command(
            account_id,
            cmd_name,
            response,
            image_id,
            telegram_file_id,
        )
    except IntegrityError:
        await bot.send_message(user_id, "Такая команда уже существует.")
        return
    await state.clear()
    commands = await SettingsService.get_chat_commands(account_id)
    kb = MessagesKeyboards.commands_list(account_id, commands, s=s)
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                settings_text("⌨️ Мои команды"), chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=kb,
            )
            return
        except Exception:
            pass
    await bot.send_message(user_id, settings_text("⌨️ Мои команды"), reply_markup=kb)


async def _start_edit_command_name(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await state.set_state(ChatCommandSG.waiting_edit_cmd_name)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_CMD_ID: cmd_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("📝 Введите команду"),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s),
    )
    await callback.answer()


async def _process_edit_cmd_name(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_id = state_data.get(StateData.SETTINGS_CMD_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not cmd_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    command = _normalize_command_name(message.text or "")
    command_error = _command_name_error(command)
    if command_error:
        await message.answer(settings_error("Команда не сохранена", command_error))
        return
    settings = await SettingsService.get_or_create_settings(account_id)
    if command.lower() == status_command_for(settings):
        await message.answer(
            settings_error(
                "Команда не сохранена",
                "Эта команда используется статусом продавца.",
            )
        )
        return
    if await _duplicate_named_entry(
        ChatCommand,
        account_id,
        ChatCommand.command,
        command,
        exclude_id=cmd_id,
    ):
        await message.answer("Такая команда уже существует.")
        return
    try:
        await SettingsService.update_chat_command_name(cmd_id, command)
    except IntegrityError:
        await message.answer("Такая команда уже существует.")
        return
    await state.clear()
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    if cmd and account_id:
        kb = MessagesKeyboards.command_detail(
            account_id, cmd_id, cmd.is_active, cmd.notify_on_use,
            cmd.response_delay or 0, getattr(cmd, "response_delay_max", None),
            bool(cmd.notify_text), s=s,
        )
        if await _edit_prompt(bot, message, prompt_msg_id, _command_detail_content(cmd), kb):
            return
        await bot.send_message(
            user_id, _command_detail_content(cmd), reply_markup=kb, parse_mode="HTML"
        )


async def _start_edit_command_response(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    command = await SettingsService.get_chat_command_by_id(cmd_id)
    if not command:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await state.set_state(ChatCommandSG.waiting_edit_cmd_response)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_CMD_ID: cmd_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "💬 Введите текст ответа\n\n"
            "Текущий ответ:\n"
            f"<blockquote><code>{_escape(command.response_text)}</code></blockquote>\n\n"
            f"{_chat_variables(include_order=False, include_message=True, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_edit_cmd_response(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_id = state_data.get(StateData.SETTINGS_CMD_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not cmd_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    response = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    await SettingsService.update_chat_command_response(cmd_id, response, image_id, telegram_file_id)
    await state.clear()
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    if cmd and account_id:
        kb = MessagesKeyboards.command_detail(
            account_id, cmd_id, cmd.is_active, cmd.notify_on_use,
            cmd.response_delay or 0, getattr(cmd, "response_delay_max", None),
            bool(cmd.notify_text), s=s,
        )
        if await _edit_prompt(bot, message, prompt_msg_id, _command_detail_content(cmd), kb):
            return
        await bot.send_message(
            user_id, _command_detail_content(cmd), reply_markup=kb, parse_mode="HTML"
        )


async def _toggle_command(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await SettingsService.toggle_chat_command(cmd_id)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}"})
    await _show_command_detail(callback, bot, state)


async def _toggle_command_notify(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await SettingsService.toggle_chat_command_notify(cmd_id)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}"})
    await _show_command_detail(callback, bot, state)


async def _start_edit_notify_text(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    current = cmd.notify_text if cmd and cmd.notify_text else None
    await state.set_state(ChatCommandSG.waiting_cmd_notify_text)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_CMD_ID: cmd_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    current_block = (
        f"\n\nТекущий шаблон:\n<blockquote><code>{_escape(current)}</code></blockquote>"
        if current else ""
    )
    await callback.message.edit_text(
        settings_text(
            "🔔 Текст уведомления"
            f"{current_block}\n\n"
            f"{_chat_variables(include_order=False, include_message=True, include_chat=True, include_command=True)}"
        ),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_cmd_notify_text(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_id = state_data.get(StateData.SETTINGS_CMD_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not cmd_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    text = message.text.strip()
    await SettingsService.update_chat_command_notify_text(cmd_id, text)
    await state.clear()
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    if cmd:
        kb = MessagesKeyboards.command_detail(
            account_id, cmd_id, cmd.is_active, cmd.notify_on_use,
            cmd.response_delay or 0, getattr(cmd, "response_delay_max", None),
            bool(cmd.notify_text), s=s,
        )
        if await _edit_prompt(bot, message, prompt_msg_id, _command_detail_content(cmd), kb):
            return
        await bot.send_message(
            user_id, _command_detail_content(cmd), reply_markup=kb, parse_mode="HTML"
        )


async def _show_command_notify_text_delete_confirm(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    s = get_strings(callback.from_user.id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await callback.message.edit_text(
        settings_text(
            "⚠️ Удаление текста уведомления\n\n"
            "Вы действительно хотите удалить текст уведомления?\n"
            "Это действие нельзя отменить."
        ),
        reply_markup=MessagesKeyboards.command_notify_text_delete_confirm(
            account_id, cmd_id, s=s
        ),
    )
    await callback.answer()


async def _delete_command_notify_text(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await SettingsService.update_chat_command_notify_text(cmd_id, None)
    callback = callback.model_copy(
        update={"data": f"{MessagesKeyboards.PREFIX_CC}:cmd:{account_id}:{cmd_id}"}
    )
    await _show_command_detail(callback, bot, state)


async def _show_command_delete_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    await callback.message.edit_text(
        settings_text(
            "⚠️ Удаление команды\n\n"
            "Вы действительно хотите удалить данную команду?\n"
            "Это действие нельзя отменить."
        ),
        reply_markup=MessagesKeyboards.command_delete_confirm(account_id, cmd_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_command(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await SettingsService.delete_chat_command(cmd_id)
    s = get_strings(callback.from_user.id)
    await callback.answer(s.cc_cmd_deleted)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_CC}:{account_id}"})
    await _show_commands(callback, bot, state)


async def _show_cmd_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    cmd = await SettingsService.get_chat_command_by_id(cmd_id)
    if not cmd:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.cmd_delay(
            account_id, cmd_id, cmd.response_delay or 0,
            getattr(cmd, "response_delay_max", None), s=s,
        ),
    )
    await callback.answer()


async def _set_cmd_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    seconds = int(parts[4])
    await SettingsService.update_chat_command_delay(cmd_id, seconds)
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.cmd_delay(
            account_id, cmd_id, seconds, None, s=s
        ),
    )
    await callback.answer()


async def _start_cmd_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await state.set_state(ChatCommandSG.waiting_cmd_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_CMD_ID: cmd_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("⏱️ Указать свою задержку\n\nВведите значение в секундах, от <code>0</code> до <code>300</code>."),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s),
    )
    await callback.answer()


async def _process_cmd_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_id = state_data.get(StateData.SETTINGS_CMD_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id or not cmd_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        seconds = int(message.text.strip())
        if not 0 <= seconds <= 300:
            raise ValueError
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>0</code> до <code>300</code>\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return
    await SettingsService.update_chat_command_delay(cmd_id, seconds)
    await state.clear()
    s = get_strings(user_id)
    markup = MessagesKeyboards.cmd_delay(account_id, cmd_id, seconds, None, s=s)
    if await _edit_prompt(bot, message, prompt_msg_id, settings_text("⏱️ Задержка"), markup):
        return
    await bot.send_message(user_id, settings_text("⏱️ Задержка"), reply_markup=markup)


async def _start_cmd_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    cmd_id = int(parts[3])
    await state.set_state(ChatCommandSG.waiting_cmd_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_CMD_ID: cmd_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайная задержка\n\nВведите диапазон в секундах, например: <code>3-10</code>."),
        reply_markup=MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_cmd_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    cmd_id = data.get(StateData.SETTINGS_CMD_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id or not cmd_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", maximum=300)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>."),
            MessagesKeyboards.command_input_cancel(account_id, cmd_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_chat_command_delay(cmd_id, start, end)
    await state.clear()
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Задержка"),
        MessagesKeyboards.cmd_delay(
            account_id, cmd_id, start, end, s=get_strings(user_id)
        ),
    )


async def _show_rule_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    rule = await SettingsService.get_responder_rule_by_id(rule_id)
    if not rule:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.rule_delay(
            account_id, rule_id, rule.response_delay or 0,
            getattr(rule, "response_delay_max", None), s=s,
        ),
    )
    await callback.answer()


async def _set_rule_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    seconds = int(parts[4])
    await SettingsService.update_responder_rule_delay(rule_id, seconds)
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.rule_delay(
            account_id, rule_id, seconds, None, s=s
        ),
    )
    await callback.answer()


async def _start_rule_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    await state.set_state(AutoResponderSG.waiting_rule_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_RULE_ID: rule_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("⏱️ Указать свою задержку\n\nВведите значение в секундах, от <code>0</code> до <code>300</code>."),
        reply_markup=MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=s),
    )
    await callback.answer()


async def _process_rule_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    rule_id = state_data.get(StateData.SETTINGS_RULE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id or not rule_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        seconds = int(message.text.strip())
        if not 0 <= seconds <= 300:
            raise ValueError
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>0</code> до <code>300</code>\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return
    await SettingsService.update_responder_rule_delay(rule_id, seconds)
    await state.clear()
    s = get_strings(user_id)
    markup = MessagesKeyboards.rule_delay(account_id, rule_id, seconds, None, s=s)
    if await _edit_prompt(bot, message, prompt_msg_id, settings_text("⏱️ Задержка"), markup):
        return
    await bot.send_message(user_id, settings_text("⏱️ Задержка"), reply_markup=markup)


async def _start_rule_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    rule_id = int(parts[3])
    await state.set_state(AutoResponderSG.waiting_rule_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_RULE_ID: rule_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайная задержка\n\nВведите диапазон в секундах, например: <code>3-10</code>."),
        reply_markup=MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_rule_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    rule_id = data.get(StateData.SETTINGS_RULE_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id or not rule_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", maximum=300)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>."),
            MessagesKeyboards.rule_input_cancel(account_id, rule_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_responder_rule_delay(rule_id, start, end)
    await state.clear()
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Задержка"),
        MessagesKeyboards.rule_delay(
            account_id, rule_id, start, end, s=get_strings(user_id)
        ),
    )


async def _show_offline(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    time_start = getattr(settings, "offline_time_start", "23:00") or "23:00"
    time_end = getattr(settings, "offline_time_end", "08:00") or "08:00"
    delay = getattr(settings, "offline_delay", 0) or 0
    exclusive = getattr(settings, "offline_exclusive_mode", False)
    offline_cooldown = getattr(settings, "offline_cooldown_hours", 0) or 0

    await bot.edit_message_text(_offline_content(settings), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.offline_menu(
            account_id, settings.offline_message_enabled,
            time_start, time_end, delay, exclusive, offline_cooldown,
            getattr(settings, "offline_delay_max", None),
            getattr(settings, "offline_cooldown_hours_max", None),
            has_custom=_has_custom_standard_template(
                settings.offline_message_template,
                DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
                settings.offline_message_image_id,
                settings.offline_message_telegram_file_id,
            ),
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )

    await callback.answer()


async def _toggle_offline(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    if (
        not settings.offline_message_enabled
        and not settings.offline_message_template
        and not settings.offline_message_image_id
        and not settings.offline_message_telegram_file_id
    ):
        await callback.answer(
            "Сначала добавьте текст или изображение офлайн-сообщения.",
            show_alert=True,
        )
        return

    await SettingsService.toggle_setting(account_id, "offline_message_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_OM}:{account_id}"})
    await _show_offline(callback, bot, state)


async def _toggle_offline_exclusive(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.toggle_setting(account_id, "offline_exclusive_mode")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_OM}:{account_id}"})
    await _show_offline(callback, bot, state)


async def _start_edit_offline(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = settings.offline_message_template or DEFAULT_OFFLINE_MESSAGE_TEMPLATE
    await state.set_state(OfflineSG.waiting_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "✏️ Изменить шаблон\n\n"
            f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code></blockquote>\n\n"
            f"{_chat_variables(include_order=False, include_offline_period=True, include_message=True, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_offline_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    text = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    await SettingsService.update_setting(account_id, "offline_message_template", text)
    await SettingsService.update_setting(account_id, "offline_message_image_id", image_id)
    await SettingsService.update_setting(account_id, "offline_message_telegram_file_id", telegram_file_id)
    await state.clear()
    settings = await SettingsService.get_or_create_settings(account_id)
    time_start = getattr(settings, "offline_time_start", "23:00") or "23:00"
    time_end = getattr(settings, "offline_time_end", "08:00") or "08:00"
    delay = getattr(settings, "offline_delay", 0) or 0
    kb = MessagesKeyboards.offline_menu(
        account_id, settings.offline_message_enabled,
        time_start, time_end, delay,
        getattr(settings, "offline_exclusive_mode", False),
        getattr(settings, "offline_cooldown_hours", 0) or 0,
        getattr(settings, "offline_delay_max", None),
        getattr(settings, "offline_cooldown_hours_max", None),
        has_custom=_has_custom_standard_template(
            settings.offline_message_template,
            DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
            settings.offline_message_image_id,
            settings.offline_message_telegram_file_id,
        ),
        s=s,
    )
    if await _edit_prompt(bot, message, prompt_msg_id, _offline_content(settings), kb):
        return
    await bot.send_message(
        user_id, _offline_content(settings), reply_markup=kb, parse_mode="HTML"
    )


async def _start_offline_time(callback: CallbackQuery, bot: Bot, state: FSMContext, which: str):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    if which == "start":
        _fsm_state = OfflineSG.waiting_time_start
        label = "🌙 Начало оффлайн-периода"
    else:
        _fsm_state = OfflineSG.waiting_time_end
        label = "☀️ Конец оффлайн-периода"
    await state.set_state(_fsm_state)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(f"{label}\n\n"
        "Введите время в формате <code>ЧЧ:ММ</code>."),
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_offline_time(message: Message, bot: Bot, state: FSMContext, which: str):
    import re
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    raw = message.text.strip()
    if not re.match(r"^\d{1,2}:\d{2}$", raw):
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    "❌ Неверный формат. Введите время как <code>ЧЧ:ММ</code>",
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
                    parse_mode="HTML")
            except Exception:
                await bot.send_message(user_id, "❌ Неверный формат. Введите время как <code>ЧЧ:ММ</code>",
                                      parse_mode="HTML")
        else:
            await bot.send_message(user_id, "❌ Неверный формат. Введите время как <code>ЧЧ:ММ</code>",
                                  parse_mode="HTML")
        return

    parts = raw.split(":")
    hours, minutes = int(parts[0]), int(parts[1])
    if hours > 23 or minutes > 59:
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    "❌ Неверное время. Часы: 0-23, минуты: 0-59.",
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
                )
            except Exception:
                await bot.send_message(user_id, "❌ Неверное время. Часы: 0-23, минуты: 0-59.")
        else:
            await bot.send_message(user_id, "❌ Неверное время. Часы: 0-23, минуты: 0-59.")
        return

    time_str = f"{hours:02d}:{minutes:02d}"
    field = "offline_time_start" if which == "start" else "offline_time_end"
    settings = await SettingsService.get_or_create_settings(account_id)
    other_time = (
        (settings.offline_time_end or "08:00")
        if which == "start"
        else (settings.offline_time_start or "23:00")
    )
    if time_str == other_time:
        error_text = settings_error(
            "Не удалось сохранить время",
            "Начало и конец периода не могут совпадать.",
        )
        if not await _edit_prompt(
            bot, message, prompt_msg_id, error_text,
            MessagesKeyboards.offline_time_cancel(account_id, s=s),
        ):
            await bot.send_message(user_id, error_text, parse_mode="HTML")
        return
    await SettingsService.update_setting(account_id, field, time_str)
    await state.clear()
    settings = await SettingsService.get_or_create_settings(account_id)
    time_start = getattr(settings, "offline_time_start", "23:00") or "23:00"
    time_end = getattr(settings, "offline_time_end", "08:00") or "08:00"
    delay_val = getattr(settings, "offline_delay", 0) or 0
    confirm_text = s.offline_time_saved.format(time=time_str)
    kb = MessagesKeyboards.offline_menu(
        account_id, settings.offline_message_enabled,
        time_start, time_end, delay_val,
        getattr(settings, "offline_exclusive_mode", False),
        getattr(settings, "offline_cooldown_hours", 0) or 0,
        getattr(settings, "offline_delay_max", None),
        getattr(settings, "offline_cooldown_hours_max", None),
        has_custom=_has_custom_standard_template(
            settings.offline_message_template,
            DEFAULT_OFFLINE_MESSAGE_TEMPLATE,
            settings.offline_message_image_id,
            settings.offline_message_telegram_file_id,
        ),
        s=s,
    )
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                confirm_text, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=kb, parse_mode="HTML",
            )
            return
        except Exception:
            pass
    await bot.send_message(
        user_id, confirm_text, parse_mode="HTML", reply_markup=kb,
    )


async def _show_offline_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    delay = getattr(settings, "offline_delay", 0) or 0
    await callback.message.edit_text(
        settings_text("⏱ Задержка"),
        reply_markup=MessagesKeyboards.offline_delay_menu(
            account_id, delay, getattr(settings, "offline_delay_max", None), s=s
        ),
    )
    await callback.answer()


async def _set_offline_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    value = int(parts[3])
    await SettingsService.update_setting(account_id, "offline_delay", value)
    await SettingsService.update_setting(account_id, "offline_delay_max", None)
    await callback.message.edit_text(
        settings_text("⏱ Задержка"),
        reply_markup=MessagesKeyboards.offline_delay_menu(
            account_id, value, None, s=get_strings(callback.from_user.id)
        ),
    )
    await callback.answer()


async def _start_offline_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(OfflineSG.waiting_delay_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        "⏱ Введите задержку в секундах (0-300):",
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_offline_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        value = int(message.text.strip())
        if value < 0 or value > 300:
            raise ValueError
    except ValueError:
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>0</code> до <code>300</code>\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>0</code> до <code>300</code>")
        return
    await SettingsService.update_setting(account_id, "offline_delay", value)
    await SettingsService.update_setting(account_id, "offline_delay_max", None)
    await state.clear()
    kb = MessagesKeyboards.offline_delay_menu(account_id, value, None, s=s)
    if await _edit_prompt(bot, message, prompt_msg_id, settings_text("⏱ Задержка"), kb):
        return
    await bot.send_message(user_id, settings_text("⏱ Задержка"), reply_markup=kb)


async def _start_offline_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(OfflineSG.waiting_delay_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайная задержка\n\nВведите диапазон в секундах, например: <code>3-10</code>."),
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_offline_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", maximum=300)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон от <code>0</code> до <code>300</code>, например: <code>3-10</code>."),
            MessagesKeyboards.offline_time_cancel(account_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_setting(account_id, "offline_delay", start)
    await SettingsService.update_setting(account_id, "offline_delay_max", end)
    await state.clear()
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱ Задержка"),
        MessagesKeyboards.offline_delay_menu(
            account_id, start, end, s=get_strings(user_id)
        ),
    )


async def _show_offline_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    settings = await SettingsService.get_or_create_settings(account_id)
    current = getattr(settings, "offline_cooldown_hours", 0) or 0
    await callback.message.edit_text(
        settings_text("⏱️ Перерыв"),
        reply_markup=MessagesKeyboards.offline_cooldown(
            account_id, current,
            getattr(settings, "offline_cooldown_hours_max", None), s=s
        ),
        parse_mode="HTML",
    )
    await callback.answer()


async def _set_offline_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    hours = int(parts[3])
    await SettingsService.update_setting(account_id, "offline_cooldown_hours", hours)
    await SettingsService.update_setting(account_id, "offline_cooldown_hours_max", None)
    await callback.message.edit_text(
        settings_text("⏱️ Перерыв"),
        reply_markup=MessagesKeyboards.offline_cooldown(
            account_id, hours, None, s=get_strings(callback.from_user.id)
        ),
    )
    await callback.answer()


async def _start_offline_cooldown_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(OfflineSG.waiting_cooldown_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("⏰ Свой кулдаун оффлайна\n\nВведите количество часов (1-720):\n\n⬇️ Отправьте число:"),
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_offline_cooldown_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        hours = int(message.text.strip())
        if hours < 1 or hours > 720:
            raise ValueError
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число от <code>1</code> до <code>720</code>.\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s))
            except Exception:
                await bot.send_message(user_id, "❌ Введите число от <code>1</code> до <code>720</code>.")
        else:
            await bot.send_message(user_id, "❌ Введите число от <code>1</code> до <code>720</code>.")
        return
    await SettingsService.update_setting(account_id, "offline_cooldown_hours", hours)
    await SettingsService.update_setting(account_id, "offline_cooldown_hours_max", None)
    await state.clear()
    s = get_strings(user_id)
    kb = MessagesKeyboards.offline_cooldown(account_id, hours, None, s=s)
    if await _edit_prompt(bot, message, prompt_msg_id, settings_text("⏱️ Перерыв"), kb):
        return
    await bot.send_message(user_id, settings_text("⏱️ Перерыв"), reply_markup=kb)


async def _start_offline_cooldown_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(OfflineSG.waiting_cooldown_random)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("🎲 Случайный cooldown\n\nВведите диапазон в часах, например: <code>3-12</code>."),
        reply_markup=MessagesKeyboards.offline_time_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_offline_cooldown_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return
    try:
        start, end = _parse_random_range(message.text or "", minimum=1, maximum=720)
    except (TypeError, ValueError):
        await bot.delete_message(message.chat.id, message.message_id)
        await _edit_prompt(
            bot, message, prompt_msg_id,
            settings_text("❌ Введите диапазон в часах, например: <code>3-12</code>."),
            MessagesKeyboards.offline_time_cancel(account_id, s=get_strings(user_id)),
        )
        return
    await bot.delete_message(message.chat.id, message.message_id)
    await SettingsService.update_setting(account_id, "offline_cooldown_hours", start)
    await SettingsService.update_setting(account_id, "offline_cooldown_hours_max", end)
    await state.clear()
    await _edit_prompt(
        bot, message, prompt_msg_id, settings_text("⏱️ Перерыв"),
        MessagesKeyboards.offline_cooldown(
            account_id, start, end, s=get_strings(user_id)
        ),
    )


async def _show_templates(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    templates = await SettingsService.get_message_templates(account_id)
    text = "📋 Заготовки сообщений"
    if templates:
        text += f"\n\n📝 Заготовок: <code>{len(templates)}</code>"

    rendered_text = settings_text(text) if templates else text
    await bot.edit_message_text(rendered_text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.templates_menu(account_id, templates, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_template_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])

    template = await SettingsService.get_message_template_by_id(tmpl_id)
    if not template:
        await callback.answer(s.err_not_found, show_alert=True)
        return

    await bot.edit_message_text(_message_template_content(template), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.template_detail(account_id, tmpl_id, template.is_active, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _start_create_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(TemplateSG.waiting_name)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("📝 Введите название заготовки"),
        reply_markup=MessagesKeyboards.template_input_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_template_name(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    name = message.text.strip()
    if await _template_name_is_long(message, name):
        return
    if await _duplicate_named_entry(
        MessageTemplate,
        account_id,
        MessageTemplate.name,
        name,
    ):
        await message.answer("Заготовка с таким названием уже существует.")
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    step2_text = settings_text(
        f"💬 Введите текст заготовки\n\n{_chat_variables(include_chat=True)}"
    )
    step2_kb = MessagesKeyboards.template_step2_cancel(account_id, s=s)

    next_msg_id = prompt_msg_id
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                step2_text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=step2_kb, parse_mode="HTML")
        except Exception:
            sent_msg = await bot.send_message(
                user_id, step2_text,
                reply_markup=step2_kb, parse_mode="HTML",
            )
            next_msg_id = sent_msg.message_id
    else:
        sent_msg = await bot.send_message(
            user_id, step2_text,
            reply_markup=step2_kb, parse_mode="HTML",
        )
        next_msg_id = sent_msg.message_id

    await state.set_state(TemplateSG.waiting_text)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: next_msg_id,
        "template_name": name,
    })


async def _process_template_text(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    name = state_data.get("template_name")
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id or not name:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    text = message.text.strip()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        await SettingsService.add_message_template(account_id, name, text)
    except IntegrityError:
        await bot.send_message(
            user_id,
            "Заготовка с таким названием уже существует.",
        )
        return
    await state.clear()
    templates = await SettingsService.get_message_templates(account_id)
    kb = MessagesKeyboards.templates_menu(account_id, templates, s=s)
    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                settings_text(
                    f"📋 Заготовки сообщений\n\n📝 Заготовок: <code>{len(templates)}</code>"
                ),
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=kb,
                parse_mode="HTML",
            )
            return
        except Exception:
            pass
    await bot.send_message(
        user_id,
        settings_text(
            f"📋 Заготовки сообщений\n\n📝 Заготовок: <code>{len(templates)}</code>"
        ),
        reply_markup=kb,
        parse_mode="HTML",
    )


async def _start_edit_template_name(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])
    template = await SettingsService.get_message_template_by_id(tmpl_id)
    if not template:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await state.set_state(TemplateSG.waiting_edit_name)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_TEMPLATE_ID: tmpl_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "📝 Введите название заготовки\n\n"
            "Текущее название:\n"
            f"<blockquote><code>{_escape(template.name)}</code></blockquote>"
        ),
        reply_markup=MessagesKeyboards.template_input_cancel(account_id, tmpl_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_edit_template_name(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    tmpl_id = state_data.get(StateData.SETTINGS_TEMPLATE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not tmpl_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    name = message.text.strip()
    if await _template_name_is_long(message, name):
        return
    if await _duplicate_named_entry(
        MessageTemplate,
        account_id,
        MessageTemplate.name,
        name,
        exclude_id=tmpl_id,
    ):
        await message.answer("Заготовка с таким названием уже существует.")
        return
    try:
        await SettingsService.update_message_template_name(tmpl_id, name)
    except IntegrityError:
        await message.answer("Заготовка с таким названием уже существует.")
        return
    await state.clear()
    template = await SettingsService.get_message_template_by_id(tmpl_id)
    if template and account_id:
        kb = MessagesKeyboards.template_detail(account_id, tmpl_id, template.is_active, s=s)
        if await _edit_prompt(
            bot, message, prompt_msg_id, _message_template_content(template), kb
        ):
            return
        await bot.send_message(
            user_id, _message_template_content(template), reply_markup=kb,
            parse_mode="HTML",
        )


async def _start_edit_template_text(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])
    template = await SettingsService.get_message_template_by_id(tmpl_id)
    if not template:
        await callback.answer(s.err_not_found, show_alert=True)
        return
    await state.set_state(TemplateSG.waiting_edit_text)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_TEMPLATE_ID: tmpl_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "💬 Введите текст заготовки\n\n"
            "Текущий текст:\n"
            f"<blockquote><code>{_escape(template.text)}</code></blockquote>\n\n"
            f"{_chat_variables(include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.template_input_cancel(account_id, tmpl_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_edit_template_text(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    account_id = state_data.get(StateData.SETTINGS_ACCOUNT_ID)
    tmpl_id = state_data.get(StateData.SETTINGS_TEMPLATE_ID)
    prompt_msg_id = state_data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not tmpl_id:
        await bot.send_message(user_id, "❌ Ошибка: начните заново")
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    await SettingsService.update_message_template_text(tmpl_id, message.text.strip())
    await state.clear()
    template = await SettingsService.get_message_template_by_id(tmpl_id)
    if template and account_id:
        kb = MessagesKeyboards.template_detail(account_id, tmpl_id, template.is_active, s=s)
        if await _edit_prompt(
            bot, message, prompt_msg_id, _message_template_content(template), kb
        ):
            return
        await bot.send_message(
            user_id, _message_template_content(template), reply_markup=kb,
            parse_mode="HTML",
        )


async def _toggle_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])
    await SettingsService.toggle_message_template(tmpl_id)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_MT}:tmpl:{account_id}:{tmpl_id}"})
    await _show_template_detail(callback, bot, state)


async def _show_template_delete_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])
    template = await SettingsService.get_message_template_by_id(tmpl_id)
    await callback.message.edit_text(
        settings_text(
            "⚠️ Удаление заготовки\n\n"
            "Вы действительно хотите удалить заготовку?\n"
            "Это действие нельзя отменить."
        ),
        reply_markup=MessagesKeyboards.template_delete_confirm(account_id, tmpl_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _delete_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    tmpl_id = int(parts[3])
    await SettingsService.delete_message_template(tmpl_id)
    s = get_strings(callback.from_user.id)
    await callback.answer(s.tmpl_deleted)
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_MT}:{account_id}"})
    await _show_templates(callback, bot, state)


async def _show_review_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        _review_content(settings),
        reply_markup=MessagesKeyboards.review_chat_message_menu(
            account_id, settings.review_chat_message_enabled,
            settings.review_chat_message_delay,
            settings.review_chat_message_delay_max,
            s=s,
            has_custom=_has_custom_standard_template(
                settings.review_chat_message_template,
                DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
                settings.review_chat_message_image_id,
                settings.review_chat_message_telegram_file_id,
            ),
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True))

    await callback.answer()


async def _toggle_review_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.review_chat_message_enabled:
        has_general_template = bool(
            settings.review_chat_message_template
            or settings.review_chat_message_image_id
            or settings.review_chat_message_telegram_file_id
        )
        async with get_session() as session:
            result = await session.execute(
                select(ReviewChatMessageTemplate.id).where(
                    ReviewChatMessageTemplate.account_id == account_id,
                    ReviewChatMessageTemplate.is_active.is_(True),
                ).limit(1)
            )
            has_star_template = result.scalar_one_or_none() is not None
        if not has_general_template and not has_star_template:
            await callback.answer(
                "Сначала добавьте сообщение или активный шаблон для оценки.",
                show_alert=True,
            )
            return

    await SettingsService.toggle_setting(account_id, "review_chat_message_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_RCM}:{account_id}"})
    await _show_review_chat_message(callback, bot, state)


async def _start_edit_review_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = (
        settings.review_chat_message_template
        or DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE
    )
    await state.set_state(ReviewChatSG.waiting_template)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        settings_text(
            "✏️ Изменить шаблон\n\n"
            f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code></blockquote>\n\n"
            f"{_chat_variables(include_stars=True, include_message=True, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.review_chat_message_edit_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_chat_message_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_message_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return

    template = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    await SettingsService.update_setting(account_id, "review_chat_message_template", template)
    await SettingsService.update_setting(account_id, "review_chat_message_image_id", image_id)
    await SettingsService.update_setting(account_id, "review_chat_message_telegram_file_id", telegram_file_id)
    await state.clear()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    settings = await SettingsService.get_or_create_settings(account_id)

    kb = MessagesKeyboards.review_chat_message_menu(
        account_id, settings.review_chat_message_enabled,
        settings.review_chat_message_delay,
        settings.review_chat_message_delay_max,
        s=s,
        has_custom=_has_custom_standard_template(
            settings.review_chat_message_template,
            DEFAULT_REVIEW_CHAT_MESSAGE_TEMPLATE,
            settings.review_chat_message_image_id,
            settings.review_chat_message_telegram_file_id,
        ),
    )
    if await _edit_prompt(bot, message, prompt_message_id, _review_content(settings), kb):
        return
    await bot.send_message(
        message.chat.id, _review_content(settings), reply_markup=kb,
        parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_review_chat_message_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.review_chat_message_delay(
            account_id, settings.review_chat_message_delay,
            settings.review_chat_message_delay_max, s=s,
        ),
    )
    await callback.answer()


async def _set_review_chat_message_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    delay = int(parts[3])
    await SettingsService.update_setting(account_id, "review_chat_message_delay", delay)
    await SettingsService.update_setting(account_id, "review_chat_message_delay_max", None)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.review_chat_message_delay(
            account_id, delay, None, s=get_strings(callback.from_user.id)
        ),
    )
    await callback.answer()


async def _start_review_chat_message_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    await state.set_state(ReviewChatSG.waiting_delay_custom)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        "⏱️ Введите задержку в секундах (0-300)",
        reply_markup=MessagesKeyboards.review_chat_message_delay_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_review_chat_message_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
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

    try:
        delay = int(message.text.strip())
        if delay < 0 or delay > 300:
            s = get_strings(user_id)
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд\n\n⬇️ Отправьте число:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id,
                        reply_markup=MessagesKeyboards.review_chat_message_delay_cancel(account_id, s=s))
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд")
            else:
                await bot.send_message(message.chat.id, "❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд")
            return
        await SettingsService.update_setting(account_id, "review_chat_message_delay", delay)
        await SettingsService.update_setting(account_id, "review_chat_message_delay_max", None)
        await state.clear()
        s = get_strings(user_id)
        menu_text = settings_text("⏱️ Задержка")
        markup = MessagesKeyboards.review_chat_message_delay(
            account_id, delay, None, s=s
        )
        if await _edit_prompt(bot, message, prompt_msg_id, menu_text, markup):
            return
        await bot.send_message(message.chat.id, menu_text, reply_markup=markup)
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.review_chat_message_delay_cancel(account_id, s=s),
                )
            except Exception:
                await bot.send_message(message.chat.id, "❌ Введите число")
        else:
            await bot.send_message(message.chat.id, "❌ Введите число")


async def _start_review_chat_message_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    await state.set_state(ReviewChatSG.waiting_delay_random)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        settings_text("⏱️ Случайная задержка\n\n"
        "Введите диапазон через дефис:\n"
        "Например: <code>3-10</code> (от 3 до 10 сек)"),
        reply_markup=MessagesKeyboards.review_chat_message_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_review_chat_message_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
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

    s = get_strings(user_id)
    cancel_kb = MessagesKeyboards.review_chat_message_delay_cancel(account_id, s=s)

    try:
        parts = message.text.strip().split("-")
        if len(parts) != 2:
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Формат: MIN-MAX (например, 3-10)\n\n⬇️ Отправьте диапазон:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id,
                        reply_markup=cancel_kb)
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Формат: MIN-MAX (например, 3-10)")
            else:
                await bot.send_message(message.chat.id, "❌ Формат: MIN-MAX (например, 3-10)")
            return
        delay_min = int(parts[0].strip())
        delay_max = int(parts[1].strip())
        if delay_min < 0 or delay_max > 300 or delay_min >= delay_max:
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Неверный диапазон (0-300, MIN < MAX)\n\n⬇️ Отправьте диапазон:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb,
                    )
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Неверный диапазон (0-300, MIN < MAX)")
            else:
                await bot.send_message(message.chat.id, "❌ Неверный диапазон (0-300, MIN < MAX)")
            return
        await SettingsService.update_setting(account_id, "review_chat_message_delay", delay_min)
        await SettingsService.update_setting(account_id, "review_chat_message_delay_max", delay_max)
        await state.clear()
        menu_text = settings_text("⏱️ Задержка")
        markup = MessagesKeyboards.review_chat_message_delay(
            account_id, delay_min, delay_max, s=s
        )
        if await _edit_prompt(bot, message, prompt_msg_id, menu_text, markup):
            return
        await bot.send_message(message.chat.id, menu_text, reply_markup=markup)
    except ValueError:
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите числа через дефис\n\n⬇️ Отправьте диапазон:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb,
                )
            except Exception:
                await bot.send_message(message.chat.id, "❌ Введите числа через дефис")
        else:
            await bot.send_message(message.chat.id, "❌ Введите числа через дефис")


async def _show_rcm_stars_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    from database.models import ReviewChatMessageTemplate
    from database.session import get_session_sync
    star_has = {}
    with get_session_sync() as session:
        for star in range(1, 6):
            tpl = session.query(ReviewChatMessageTemplate).filter_by(
                account_id=account_id, stars=star
            ).first()
            star_has[star] = bool(tpl)
    text = "⭐ <b>Ответы по звёздам</b>"
    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.rcm_stars_menu(account_id, star_has, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _show_rcm_star_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])
    from database.models import ReviewChatMessageTemplate
    from database.session import get_session_sync
    with get_session_sync() as session:
        tpl = session.query(ReviewChatMessageTemplate).filter_by(
            account_id=account_id, stars=star
        ).first()
        has_template = bool(tpl)
        tpl_text = tpl.template_text if tpl else None
        has_image = bool(tpl.image_id) if tpl else False

    stars_display = "⭐" * star
    settings = await SettingsService.get_or_create_settings(account_id)
    preview = tpl_text if has_template else settings.review_chat_message_template
    if preview is None:
        preview = "Спасибо за отзыв, $username! 🌟\nБуду рад видеть вас снова!"
    quote = f"<blockquote><code>{_escape(preview)}</code>"
    if has_image:
        quote += "\n\n📷 Изображение"
    quote += "</blockquote>"
    text = f"{stars_display}\n\nТекущий шаблон:\n{quote}"
    await bot.edit_message_text(settings_text(text), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.rcm_star_detail(account_id, star, has_template, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _start_rcm_star_edit(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])
    from database.models import ReviewChatMessageTemplate
    from database.session import get_session_sync
    with get_session_sync() as session:
        tpl = session.query(ReviewChatMessageTemplate).filter_by(
            account_id=account_id, stars=star
        ).first()
        current = tpl.template_text if tpl else None
    if current is None:
        settings = await SettingsService.get_or_create_settings(account_id)
        current = settings.review_chat_message_template
    if current is None:
        current = "Спасибо за отзыв, $username! 🌟\nБуду рад видеть вас снова!"
    await state.set_state(ReviewChatSG.waiting_star_template)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_STAR_RATING: star,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text(
            "✏️ Изменить шаблон\n\n"
            f"Текущий шаблон:\n<blockquote><code>{_escape(current)}</code></blockquote>\n\n"
            f"{_chat_variables(include_stars=True, include_message=True, include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.rcm_star_edit_cancel(account_id, star, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_rcm_star_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    star = data.get(StateData.SETTINGS_STAR_RATING)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id or not star:
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    template_text = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    from database.models import ReviewChatMessageTemplate
    from database.session import get_session_sync
    with get_session_sync() as session:
        tpl = session.query(ReviewChatMessageTemplate).filter_by(
            account_id=account_id, stars=star
        ).first()
        if tpl:
            if template_text:
                tpl.template_text = template_text
            if image_id is not None:
                tpl.image_id = image_id
                tpl.telegram_file_id = telegram_file_id
        else:
            tpl = ReviewChatMessageTemplate(
                account_id=account_id,
                stars=star,
                template_text=template_text or None,
                image_id=image_id,
                telegram_file_id=telegram_file_id,
            )
            session.add(tpl)

    await state.clear()

    stars_display = "⭐" * star
    saved_text = template_text or "— без текста —"
    if len(saved_text) > 200:
        saved_text = saved_text[:200] + "…"
    quote = f"<blockquote><code>{_escape(saved_text)}</code>"
    if image_id:
        quote += "\n\n📷 Изображение"
    quote += "</blockquote>"
    detail_text = settings_text(f"{stars_display}\n\nТекущий шаблон:\n{quote}")
    kb = MessagesKeyboards.rcm_star_detail(account_id, star, True, s=s)
    if await _edit_prompt(bot, message, prompt_msg_id, detail_text, kb):
        return
    await bot.send_message(user_id, detail_text, reply_markup=kb, parse_mode="HTML")


async def _delete_rcm_star_template(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    star = int(parts[3])
    from database.models import ReviewChatMessageTemplate
    from database.session import get_session_sync
    with get_session_sync() as session:
        tpl = session.query(ReviewChatMessageTemplate).filter_by(
            account_id=account_id, stars=star
        ).first()
        if tpl:
            session.delete(tpl)
    callback = callback.model_copy(
        update={
            "data": (
                f"{MessagesKeyboards.PREFIX_RCM}:star:"
                f"{account_id}:{star}"
            )
        }
    )
    await _show_rcm_star_detail(callback, bot, state)


@staticmethod
def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def _show_confirmation_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(_confirmation_content(settings), chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=MessagesKeyboards.confirmation_chat_message_menu(
            account_id, settings.confirmation_chat_message_enabled,
            settings.confirmation_chat_message_delay,
            settings.confirmation_chat_message_delay_max,
            s=s,
            has_custom=_has_custom_standard_template(
                settings.confirmation_chat_message_template,
                DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
                settings.confirmation_chat_message_image_id,
                settings.confirmation_chat_message_telegram_file_id,
            ),
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )

    await callback.answer()


async def _toggle_confirmation_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[2])
    await SettingsService.toggle_setting(account_id, "confirmation_chat_message_enabled")
    callback = callback.model_copy(update={'data': f"{MessagesKeyboards.PREFIX_CCM}:{account_id}"})
    await _show_confirmation_chat_message(callback, bot, state)


async def _start_edit_confirmation_chat_message(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    template = (
        settings.confirmation_chat_message_template
        or DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE
    )
    await state.set_state(ConfirmationChatSG.waiting_template)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        settings_text(
            "✏️ Изменить шаблон\n\n"
            f"Текущий шаблон:\n<blockquote><code>{_escape(template)}</code></blockquote>\n\n"
            f"{_chat_variables(include_chat=True)}"
        ),
        reply_markup=MessagesKeyboards.confirmation_chat_message_edit_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_confirmation_chat_message_template(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_message_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    if not account_id:
        await state.clear()
        return

    template = (message.caption or message.text or "").strip()

    image_id = None
    telegram_file_id = None
    if message.photo:
        try:
            image_id, telegram_file_id = await _upload_photo_to_funpay(message, bot, account_id, user_id)
        except Exception:
            logger.exception("settings photo upload failed")
            await bot.send_message(
                user_id,
                settings_error("Не удалось загрузить фото", "Проверьте файл и попробуйте снова."),
            )
            await state.clear()
            return

    await SettingsService.update_setting(account_id, "confirmation_chat_message_template", template)
    await SettingsService.update_setting(account_id, "confirmation_chat_message_image_id", image_id)
    await SettingsService.update_setting(account_id, "confirmation_chat_message_telegram_file_id", telegram_file_id)
    await state.clear()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    settings = await SettingsService.get_or_create_settings(account_id)

    kb = MessagesKeyboards.confirmation_chat_message_menu(
        account_id, settings.confirmation_chat_message_enabled,
        settings.confirmation_chat_message_delay,
        settings.confirmation_chat_message_delay_max,
        s=s,
        has_custom=_has_custom_standard_template(
            settings.confirmation_chat_message_template,
            DEFAULT_CONFIRMATION_CHAT_MESSAGE_TEMPLATE,
            settings.confirmation_chat_message_image_id,
            settings.confirmation_chat_message_telegram_file_id,
        ),
    )
    if await _edit_prompt(
        bot, message, prompt_message_id, _confirmation_content(settings), kb
    ):
        return
    await bot.send_message(
        message.chat.id, _confirmation_content(settings), reply_markup=kb,
        parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_confirmation_chat_message_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.confirmation_chat_message_delay(
            account_id, settings.confirmation_chat_message_delay,
            settings.confirmation_chat_message_delay_max, s=s,
        ),
    )
    await callback.answer()


async def _set_confirmation_chat_message_delay(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    delay = int(parts[3])
    await SettingsService.update_setting(account_id, "confirmation_chat_message_delay", delay)
    await SettingsService.update_setting(account_id, "confirmation_chat_message_delay_max", None)
    await callback.message.edit_text(
        settings_text("⏱️ Задержка"),
        reply_markup=MessagesKeyboards.confirmation_chat_message_delay(
            account_id, delay, None, s=get_strings(callback.from_user.id)
        ),
    )
    await callback.answer()


async def _start_confirmation_chat_message_delay_custom(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    await state.set_state(ConfirmationChatSG.waiting_delay_custom)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        "⏱️ Введите задержку в секундах (0-300)",
        reply_markup=MessagesKeyboards.confirmation_chat_message_delay_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_confirmation_chat_message_delay_custom(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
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

    try:
        delay = int(message.text.strip())
        if delay < 0 or delay > 300:
            s = get_strings(user_id)
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд\n\n⬇️ Отправьте число:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id,
                        reply_markup=MessagesKeyboards.confirmation_chat_message_delay_cancel(account_id, s=s))
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд")
            else:
                await bot.send_message(message.chat.id, "❌ Задержка должна быть от <code>0</code> до <code>300</code> секунд")
            return
        await SettingsService.update_setting(account_id, "confirmation_chat_message_delay", delay)
        await SettingsService.update_setting(account_id, "confirmation_chat_message_delay_max", None)
        await state.clear()
        s = get_strings(user_id)
        menu_text = settings_text("⏱️ Задержка")
        markup = MessagesKeyboards.confirmation_chat_message_delay(
            account_id, delay, None, s=s
        )
        if await _edit_prompt(bot, message, prompt_msg_id, menu_text, markup):
            return
        await bot.send_message(message.chat.id, menu_text, reply_markup=markup)
    except ValueError:
        s = get_strings(user_id)
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите число\n\n⬇️ Отправьте число:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id,
                    reply_markup=MessagesKeyboards.confirmation_chat_message_delay_cancel(account_id, s=s),
                )
            except Exception:
                await bot.send_message(message.chat.id, "❌ Введите число")
        else:
            await bot.send_message(message.chat.id, "❌ Введите число")


async def _start_confirmation_chat_message_delay_random(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[2])
    await state.set_state(ConfirmationChatSG.waiting_delay_random)
    await state.update_data({StateData.SETTINGS_ACCOUNT_ID: account_id,
                    StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id})
    await callback.message.edit_text(
        settings_text("⏱️ Случайная задержка\n\n"
        "Введите диапазон через дефис:\n"
        "Например: <code>3-10</code> (от 3 до 10 сек)"),
        reply_markup=MessagesKeyboards.confirmation_chat_message_delay_cancel(account_id, s=s),
        parse_mode="HTML",
    )
    await callback.answer()


async def _process_confirmation_chat_message_delay_random(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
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

    s = get_strings(user_id)
    cancel_kb = MessagesKeyboards.confirmation_chat_message_delay_cancel(account_id, s=s)

    try:
        parts = message.text.strip().split("-")
        if len(parts) != 2:
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Формат: MIN-MAX (например, 3-10)\n\n⬇️ Отправьте диапазон:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb,
                    )
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Формат: MIN-MAX (например, 3-10)")
            else:
                await bot.send_message(message.chat.id, "❌ Формат: MIN-MAX (например, 3-10)")
            return
        delay_min = int(parts[0].strip())
        delay_max = int(parts[1].strip())
        if delay_min < 0 or delay_max > 300 or delay_min >= delay_max:
            if prompt_msg_id:
                try:
                    await bot.edit_message_text(
                        settings_text("❌ Неверный диапазон (0-300, MIN < MAX)\n\n⬇️ Отправьте диапазон:"),
                        chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb,
                    )
                except Exception:
                    await bot.send_message(message.chat.id, "❌ Неверный диапазон (0-300, MIN < MAX)")
            else:
                await bot.send_message(message.chat.id, "❌ Неверный диапазон (0-300, MIN < MAX)")
            return
        await SettingsService.update_setting(account_id, "confirmation_chat_message_delay", delay_min)
        await SettingsService.update_setting(account_id, "confirmation_chat_message_delay_max", delay_max)
        await state.clear()
        menu_text = settings_text("⏱️ Задержка")
        markup = MessagesKeyboards.confirmation_chat_message_delay(
            account_id, delay_min, delay_max, s=s
        )
        if await _edit_prompt(bot, message, prompt_msg_id, menu_text, markup):
            return
        await bot.send_message(message.chat.id, menu_text, reply_markup=markup)
    except ValueError:
        if prompt_msg_id:
            try:
                await bot.edit_message_text(
                    settings_text("❌ Введите числа через дефис\n\n⬇️ Отправьте диапазон:"),
                    chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=cancel_kb,
                )
            except Exception:
                await bot.send_message(message.chat.id, "❌ Введите числа через дефис")
        else:
            await bot.send_message(message.chat.id, "❌ Введите числа через дефис")
