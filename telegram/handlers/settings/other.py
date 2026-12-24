import asyncio
import json
import logging
from datetime import datetime, timezone
from html import escape

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext
from sqlalchemy import text

from database.default_messages import (
    DEFAULT_VACATION_REPLY_TEXT,
)
from telegram.keyboards.settings_other_kb import OtherKeyboards, TIMEZONES, tz_label
from telegram.handlers.settings.ui import (
    settings_error,
    settings_screen,
    settings_text,
)
from telegram.states import OtherSG, VacationSG
from services.redis_locks import redis_lock
from database.session import get_session, get_session_sync
from database.models import AccountSettings
from services.encryption_service import get_encryption_service
from services.timezone_defaults import (
    timezone_name_for_offset,
)
from telegram.locales import get_strings, get_lang, set_lang

logger = logging.getLogger(__name__)

router = Router()


def _has_custom_standard_template(value: str | None, default: str) -> bool:
    return (value or default) != default


class _EditableSettingsMessage:
    def __init__(self, bot: Bot, chat_id: int, message_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._message_id = message_id

    async def edit_text(self, text: str, **kwargs):
        return await self._bot.edit_message_text(
            text,
            chat_id=self._chat_id,
            message_id=self._message_id,
            **kwargs,
        )


class _SyntheticSettingsCallback:
    def __init__(
        self,
        *,
        bot: Bot,
        message: Message,
        message_id: int,
        data: str,
    ) -> None:
        self.from_user = message.from_user
        self.data = data
        self.message = _EditableSettingsMessage(
            bot,
            message.chat.id,
            message_id,
        )

    async def answer(self, *args, **kwargs) -> None:
        return None


def _parse_vacation_cooldown_range(raw: str) -> tuple[int, int]:
    normalized = raw.strip().replace("—", "-").replace("–", "-")
    for separator in ("-", ",", ";", " "):
        parts = [part.strip() for part in normalized.split(separator) if part.strip()]
        if len(parts) == 2:
            start, end = map(int, parts)
            if 1 <= start < end <= 720:
                return start, end
            break
    raise ValueError


def _vacation_variables_text() -> str:
    variables = [
        ("$date", "дата ДД.ММ.ГГГГ"),
        ("$date_text", "дата без года"),
        ("$full_date_text", "полная дата"),
        ("$time", "время ЧЧ:ММ"),
        ("$full_time", "время ЧЧ:ММ:СС"),
        ("$username", "ник покупателя"),
        ("$message_text", "текст сообщения"),
        ("$chat_id", "ID чата"),
        ("$chat_name", "название чата"),
        ("$chat_link", "ссылка на чат"),
        ("$my_name", "ваш ник"),
    ]
    return "📋 <b>Переменные:</b>\n" + "\n".join(
        f"• <code>{name}</code> — {description}"
        for name, description in variables
    )


def _vacation_reply_menu_text(reply_text: str | None) -> str:
    text_msg = "✉️ <b>Текст автоответа</b>"
    if reply_text:
        text_msg += (
            "\n\nТекущий текст:\n"
            f"<blockquote><code>{escape(reply_text[:500])}</code></blockquote>"
        )
    return settings_text(text_msg)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:menu:"))
async def handle_other_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_other_menu(callback, bot, account_id)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:lang:") & ~F.data.contains("set_lang"))
async def handle_lang_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_lang_menu(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:set_lang:"))
async def handle_set_lang(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lang_code = parts[3]
    await _set_lang(callback, bot, account_id, lang_code)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:instruction:"))
async def handle_instructions_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    from telegram.instructions import instructions_enabled, set_instructions_enabled

    account_id = int(callback.data.split(":")[-1])
    user_id = callback.from_user.id
    enabled = not await asyncio.to_thread(instructions_enabled, user_id)
    await asyncio.to_thread(set_instructions_enabled, user_id, enabled)
    await callback.answer(
        "📖 Инструкции включены" if enabled else "📖 Инструкции выключены"
    )
    await _show_other_menu(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:timezone:"))
async def handle_timezone_open(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    await state.clear()
    await _show_timezone_picker(callback, bot, account_id, page=1)


@router.callback_query(
    F.data.startswith(f"{OtherKeyboards.PREFIX}:tz_page_input:")
)
async def handle_timezone_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_timezone_page_input(callback, state)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:tz_page:"))
async def handle_timezone_page(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    await state.clear()
    await _show_timezone_picker(callback, bot, account_id, page)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:tz_pick:"))
async def handle_timezone_pick(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    idx = int(parts[3])
    await _save_timezone(callback, bot, account_id, idx)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:back:"))
async def handle_back_to_other_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_other_menu(callback, bot, account_id)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX}:vacation:"))
async def handle_vacation_redirect(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_vacation_menu(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:menu:"))
async def handle_vacation_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_vacation_menu(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:reply_menu:"))
async def handle_vacation_reply_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_vacation_reply_menu(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:accumulate:"))
async def handle_vacation_accumulate(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation_option(callback, bot, account_id, "vacation_accumulate_messages")


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:toggle:"))
async def handle_vacation_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:lots:"))
async def handle_vacation_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation_option(callback, bot, account_id, "vacation_deactivate_lots")


@router.callback_query(
    F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:reply:")
    & ~F.data.contains("reply_text")
    & ~F.data.contains("reply_menu")
)
async def handle_vacation_reply(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation_option(callback, bot, account_id, "vacation_reply_enabled")


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:reply_text:"))
async def handle_vacation_reply_text(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _start_vacation_reply_text(callback, bot, state, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:reply_reset:"))
async def handle_vacation_reply_reset(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if settings:
            settings.vacation_reply_text = DEFAULT_VACATION_REPLY_TEXT
            session.commit()
    await _show_vacation_reply_menu(callback, bot, account_id)


@router.callback_query(
    F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:cooldown:")
    & ~F.data.contains("cooldown_set")
)
async def handle_vacation_cooldown(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _show_cooldown_picker(callback, bot, account_id)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:cooldown_set:"))
async def handle_vacation_cooldown_set(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    account_id, hours = int(parts[2]), int(parts[3])
    await _set_cooldown(callback, bot, account_id, hours)


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:cooldown_custom:"))
async def handle_vacation_cooldown_custom(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    account_id = int(callback.data.split(":")[-1])
    await _start_vacation_cooldown_input(
        callback,
        state,
        account_id,
        random_range=False,
    )


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:cooldown_random:"))
async def handle_vacation_cooldown_random(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    account_id = int(callback.data.split(":")[-1])
    await _start_vacation_cooldown_input(
        callback,
        state,
        account_id,
        random_range=True,
    )


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:notif:"))
async def handle_vacation_notif(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation_option(callback, bot, account_id, "vacation_mute_notifications")


@router.callback_query(F.data.startswith(f"{OtherKeyboards.PREFIX_VACATION}:auto:"))
async def handle_vacation_auto(callback: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(callback.data.split(":")[-1])
    await _toggle_vacation_option(callback, bot, account_id, "vacation_pause_automations")


@router.message(OtherSG.waiting_timezone_page)
async def handle_timezone_page_text(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_timezone_page_input(message, bot, state)


@router.message(VacationSG.waiting_reply_text)
async def handle_vacation_reply_text_msg(message: Message, bot: Bot, state: FSMContext):
    await _process_vacation_reply_text(message, bot, state)


@router.message(VacationSG.waiting_cooldown_custom)
@router.message(VacationSG.waiting_cooldown_random)
async def handle_vacation_cooldown_text(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_vacation_cooldown_input(message, bot, state)


async def _show_other_menu(callback: CallbackQuery, bot: Bot, account_id: int):
    s = get_strings(callback.from_user.id)
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        tz_offset = getattr(settings, "timezone_offset", 3.0) if settings else 3.0
        vacation_enabled = (
            bool(getattr(settings, "vacation_enabled", False))
            if settings
            else False
        )

    from telegram.instructions import instructions_enabled

    show_instructions = await asyncio.to_thread(
        instructions_enabled, callback.from_user.id
    )
    await callback.message.edit_text(
        settings_screen(s.other_menu_title),
        reply_markup=OtherKeyboards.other_menu(
            account_id,
            tz_offset,
            s=s,
            vacation_enabled=vacation_enabled,
            instructions_enabled=show_instructions,
        ),
    )


async def _show_lang_menu(callback: CallbackQuery, bot: Bot, account_id: int):
    s = get_strings(callback.from_user.id)
    lang = get_lang(callback.from_user.id)
    await callback.message.edit_text(
        s.lang_menu_title,
        reply_markup=OtherKeyboards.lang_menu(account_id, lang, s=s),
    )
    await callback.answer()


async def _set_lang(callback: CallbackQuery, bot: Bot, account_id: int, lang_code: str):
    if lang_code not in ("ru", "en", "uk"):
        await callback.answer("❌", show_alert=False)
        return
    set_lang(callback.from_user.id, lang_code)
    s = get_strings(callback.from_user.id)
    await callback.message.edit_text(
        s.lang_menu_title,
        reply_markup=OtherKeyboards.lang_menu(account_id, lang_code, s=s),
    )
    await callback.answer()


async def _show_timezone_picker(callback: CallbackQuery, bot: Bot, account_id: int, page: int = 1):
    s = get_strings(callback.from_user.id)
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        current_offset = getattr(settings, "timezone_offset", 3.0) if settings else 3.0

    text_msg = (
        f"{s.other_timezone_title}\n\n"
        f"{s.other_timezone_current.format(label=tz_label(current_offset))}"
    )
    await callback.message.edit_text(
        settings_text(text_msg),
        reply_markup=OtherKeyboards.timezone_picker(account_id, current_offset, page),
    )


async def _start_timezone_page_input(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    if len(parts) < 5:
        await callback.answer()
        return
    account_id = int(parts[2])
    total_pages = int(parts[3])
    current_page = int(parts[4])
    await state.set_state(OtherSG.waiting_timezone_page)
    await state.update_data(
        account_id=account_id,
        total_pages=total_pages,
        current_page=current_page,
        prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            "🕐 <b>Часовой пояс</b>\n\n"
            f"Всего страниц: <code>{total_pages}</code>\n\n"
            "⬇️ Отправьте номер страницы:"
        ),
        reply_markup=OtherKeyboards.timezone_page_input_cancel(
            account_id,
            current_page,
            s=get_strings(callback.from_user.id),
        ),
    )
    await callback.answer()


async def _process_timezone_page_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    account_id = data.get("account_id")
    total_pages = int(data.get("total_pages", 1))
    current_page = int(data.get("current_page", 1))
    prompt_message_id = data.get("prompt_message_id")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not prompt_message_id:
        await state.clear()
        return

    try:
        page = int((message.text or "").strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except (TypeError, ValueError):
        await bot.edit_message_text(
            settings_error(
                "Неверный номер страницы",
                (
                    "Введите число от <code>1</code> "
                    f"до <code>{total_pages}</code>."
                ),
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=OtherKeyboards.timezone_page_input_cancel(
                account_id,
                current_page,
                s=get_strings(message.from_user.id),
            ),
        )
        return

    synthetic_callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{OtherKeyboards.PREFIX}:tz_page:{account_id}:{page}",
    )
    await state.clear()
    await _show_timezone_picker(
        synthetic_callback,
        bot,
        account_id,
        page,
    )


async def _save_timezone(callback: CallbackQuery, bot: Bot, account_id: int, tz_idx: int):
    if tz_idx < 0 or tz_idx >= len(TIMEZONES):
        await callback.answer("Неверный индекс", show_alert=True)
        return

    offset, label, cities = TIMEZONES[tz_idx]

    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings:
            await callback.answer("Настройки не найдены", show_alert=True)
            return
        settings.timezone_offset = offset
        settings.timezone_name = timezone_name_for_offset(offset)
        session.commit()
    from services.timezone_defaults import forget_cached_timezones

    forget_cached_timezones()

    page = tz_idx // 6 + 1
    await _show_timezone_picker(callback, bot, account_id, page)
    await callback.answer()


async def _show_vacation_menu(callback: CallbackQuery, bot: Bot, account_id: int):
    async with get_session() as session:
        result = await session.execute(
            text("""
                SELECT acs.vacation_enabled, acs.vacation_deactivate_lots,
                       acs.vacation_reply_enabled, acs.vacation_reply_text,
                       acs.vacation_mute_notifications, acs.vacation_accumulate_messages,
                       acs.vacation_pause_automations,
                       acs.vacation_saved_lots
                FROM account_settings acs
                WHERE acs.account_id = :id
            """),
            {"id": account_id}
        )
        row = result.fetchone()

    if not row:
        await callback.answer("❌ Настройки не найдены", show_alert=True)
        return

    (
        vacation_enabled,
        deactivate_lots,
        reply_enabled,
        reply_text,
        mute_notifications,
        accumulate_messages,
        pause_automations,
        saved_lots_raw,
    ) = row

    pending_restore = 0
    if not vacation_enabled:
        try:
            saved_lots = json.loads(saved_lots_raw or "[]")
            pending_restore = len(saved_lots) if isinstance(saved_lots, list) else 0
        except (TypeError, ValueError):
            pending_restore = 0

    screen_text = "🏖 <b>Отпуск</b>"
    if pending_restore:
        screen_text += (
            "\n\n⏳ Восстановление лотов продолжается в фоне. "
            f"Осталось: <b>{pending_restore}</b>."
        )

    try:
        await callback.message.edit_text(
            settings_screen(screen_text),
            reply_markup=OtherKeyboards.vacation_menu(
                account_id,
                vacation_enabled,
                deactivate_lots,
                reply_enabled,
                bool(reply_text),
                mute_notifications,
                bool(accumulate_messages),
                pause_automations,
            ),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise
    await callback.answer()


_VACATION_AUTOMATION_FIELDS = (
    "auto_delivery_enabled",
    "review_response_enabled",
    "welcome_message_enabled",
    "auto_responder_enabled",
    "chat_commands_enabled",
    "offline_message_enabled",
    "review_chat_message_enabled",
    "confirmation_chat_message_enabled",
    "auto_raise_enabled",
    "auto_withdrawal_enabled",
    "reminder_enabled",
    "auto_refund_enabled",
    "enable_auto_delivery",
    "enable_auto_responder",
    "enable_chat_commands",
    "enable_offline_messages",
    "enable_review_responses",
    "enable_welcome_message",
)


def _persist_vacation_transition(
    account_id: int,
    enabling: bool,
    pause_automations: bool,
    saved_lots: list[int],
    saved_automations: dict[str, bool],
) -> None:
    with get_session_sync() as session:
        settings = (
            session.query(AccountSettings)
            .filter_by(account_id=account_id)
            .with_for_update()
            .first()
        )
        if not settings or settings.vacation_enabled == enabling:
            raise RuntimeError("Состояние режима уже изменилось.")

        if enabling:
            if pause_automations:
                saved_automations = {
                    field: bool(getattr(settings, field, False))
                    for field in _VACATION_AUTOMATION_FIELDS
                }
                for field in _VACATION_AUTOMATION_FIELDS:
                    setattr(settings, field, False)
            settings.vacation_saved_automations = json.dumps(
                saved_automations
            )
            settings.vacation_saved_lots = json.dumps(saved_lots)
            settings.vacation_enabled = True
            settings.vacation_started_at = datetime.now(timezone.utc)
        else:
            if pause_automations:
                for field, old_value in saved_automations.items():
                    if getattr(settings, field, False) is False:
                        setattr(settings, field, bool(old_value))
            settings.vacation_saved_automations = None
            settings.vacation_saved_lots = (
                json.dumps(saved_lots) if saved_lots else None
            )
            settings.vacation_enabled = False
            settings.vacation_started_at = None
        session.commit()
        from services.vacation_control import invalidate_vacation_cache
        invalidate_vacation_cache(account_id)


def _apply_vacation_transition(
    account_id: int,
) -> tuple[bool, bool, str | None]:
    # Переход в отпуск и обратно идёт под общей блокировкой.
    from database.models import FunPayAccount
    from funpay_api.account import Account, parse_proxy

    with redis_lock(f"vacation:{account_id}", ttl=300, wait=2) as acquired:
        if not acquired:
            return False, False, "Переключение уже выполняется."

        with get_session_sync() as session:
            settings = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            if not settings:
                return False, False, "Настройки не найдены."

            enabling = not settings.vacation_enabled
            configured_deactivate_lots = bool(
                settings.vacation_deactivate_lots
            )
            configured_pause_automations = bool(
                settings.vacation_pause_automations
            )
            saved_lots = json.loads(settings.vacation_saved_lots or "[]")
            saved_automations = json.loads(
                settings.vacation_saved_automations or "{}"
            )
            if enabling and saved_lots:
                return (
                    False,
                    True,
                    "Сначала дождитесь восстановления лотов после прошлого отпуска.",
                )
            # При выходе верим сохранённому снимку, а не текущим настройкам.
            deactivate_lots = configured_deactivate_lots if enabling else False
            pause_automations = (
                configured_pause_automations
                if enabling
                else bool(saved_automations)
            )

        fp = None
        if deactivate_lots:
            with get_session_sync() as session:
                account = (
                    session.query(FunPayAccount)
                    .filter_by(id=account_id)
                    .first()
                )
            if not account:
                return False, enabling, "Аккаунт больше недоступен."
            try:
                encryption = get_encryption_service()
                golden_key = encryption.decrypt(account.golden_key_encrypted)
                proxy = None
                if account.proxy_encrypted:
                    proxy = parse_proxy(
                        encryption.decrypt(account.proxy_encrypted)
                    )
                fp = Account(golden_key=golden_key, proxy=proxy)
                fp.get()
            except Exception as error:
                logger.error(
                    "[%s] vacation transition connection failed: %s",
                    account_id,
                    error,
                )
                return False, enabling, "Не удалось подключиться к FunPay."

        changed_lots: list[int] = []
        try:
            if enabling and deactivate_lots and fp is not None:
                active_lots = [
                    int(lot["lot_id"])
                    for lot in fp.get_lots()
                    if lot.get("active") and lot.get("lot_id")
                ]
                for lot_id in active_lots:
                    fp.set_lot_active(lot_id, False)
                    changed_lots.append(lot_id)
                saved_lots = active_lots

        except Exception as error:
            logger.exception(
                "[%s] vacation lot transition failed",
                account_id,
            )
            if fp is not None:
                rollback_state = enabling
                for lot_id in reversed(changed_lots):
                    try:
                        fp.set_lot_active(lot_id, rollback_state)
                    except Exception:
                        logger.exception(
                            "[%s] vacation lot rollback failed for %s",
                            account_id,
                            lot_id,
                        )
            return (
                False,
                enabling,
                "Не удалось изменить состояние лотов. "
                "Проверьте подключение к FunPay и попробуйте снова.",
            )

        try:
            _persist_vacation_transition(
                account_id,
                enabling,
                pause_automations,
                saved_lots,
                saved_automations,
            )
        except Exception as error:
            logger.exception(
                "[%s] vacation database transition failed",
                account_id,
            )
            if fp is not None:
                rollback_state = enabling
                for lot_id in reversed(changed_lots):
                    try:
                        fp.set_lot_active(lot_id, rollback_state)
                    except Exception:
                        logger.exception(
                            "[%s] vacation database rollback failed for %s",
                            account_id,
                            lot_id,
                        )
            return (
                False,
                enabling,
                "Не удалось сохранить режим. Попробуйте снова.",
            )

        return True, enabling, None


async def _toggle_vacation(callback: CallbackQuery, bot: Bot, account_id: int):
    ok, enabling, error = await asyncio.to_thread(
        _apply_vacation_transition,
        account_id,
    )
    if not ok:
        await callback.answer(
            f"❌ {error or 'Не удалось изменить режим.'}",
            show_alert=True,
        )
        return

    if not enabling:
        await _send_accumulated_messages_confirmed(
            bot,
            account_id,
            callback.from_user.id,
        )

    await _show_vacation_menu(callback, bot, account_id)


async def _send_accumulated_messages_confirmed(
    bot,
    account_id: int,
    user_id: int,
) -> None:
    from workers.notification_formatter import format_new_message_notification
    from workers.notification_sender import deliver_notification_confirmed

    def _load_messages() -> list[dict]:
        with get_session_sync() as session:
            record = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            if (
                not record
                or not getattr(record, "vacation_accumulate_messages", True)
                or not record.vacation_accumulated_messages
            ):
                return []
            try:
                value = json.loads(record.vacation_accumulated_messages)
            except (TypeError, ValueError):
                return []
            return value if isinstance(value, list) else []

    def _save_remaining(messages: list[dict]) -> None:
        with get_session_sync() as session:
            record = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            if not record:
                return
            record.vacation_accumulated_messages = (
                json.dumps(messages) if messages else None
            )
            session.commit()

    def _load_overflow_count() -> int:
        with get_session_sync() as session:
            record = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            return int(
                getattr(
                    record,
                    "vacation_accumulated_overflow_count",
                    0,
                )
                or 0
            )

    def _clear_overflow_count() -> None:
        with get_session_sync() as session:
            record = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            if record:
                record.vacation_accumulated_overflow_count = 0
                session.commit()

    remaining = await asyncio.to_thread(_load_messages)
    while remaining:
        message_data = remaining[0]
        try:
            text_d, kb_d = format_new_message_notification(
                account_name=message_data.get("account_name", ""),
                chat_name=message_data["chat_name"],
                message_text=message_data["message_text"],
                date_str=message_data["date_str"],
                time_str=message_data["time_str"],
                chat_id=message_data["chat_id"],
                image_name=message_data.get("image_name"),
                image_url=message_data.get("image_url"),
                is_brief=False,
                user_id=user_id,
                account_id=account_id,
            )
            text_b, kb_b = format_new_message_notification(
                account_name=message_data.get("account_name", ""),
                chat_name=message_data["chat_name"],
                message_text=message_data["message_text"],
                date_str=message_data["date_str"],
                time_str=message_data["time_str"],
                chat_id=message_data["chat_id"],
                image_name=message_data.get("image_name"),
                image_url=message_data.get("image_url"),
                is_brief=True,
                user_id=user_id,
                account_id=account_id,
            )
            delivered = await deliver_notification_confirmed(
                bot,
                user_id,
                account_id,
                "new_message",
                text_d,
                text_b,
                kb_d,
                kb_b,
                image_url=message_data.get("image_url"),
            )
            if not delivered:
                break
            remaining.pop(0)
            await asyncio.to_thread(_save_remaining, remaining)
            if remaining:
                await asyncio.sleep(0.05)
        except Exception:
            logger.exception(
                "[%s] vacation accumulated message delivery failed",
                account_id,
            )
            break

    if remaining:
        return

    overflow_count = await asyncio.to_thread(_load_overflow_count)
    if overflow_count:
        overflow_text = (
            "⚠️ <b>Сообщения за время отпуска</b>\n\n"
            "Кроме показанных уведомлений поступило ещё "
            f"<code>{overflow_count}</code> сообщений. "
            "Откройте чаты FunPay, чтобы просмотреть их."
        )
        delivered = await deliver_notification_confirmed(
            bot,
            user_id,
            account_id,
            "new_message",
            overflow_text,
            overflow_text,
        )
        if delivered:
            await asyncio.to_thread(_clear_overflow_count)


def _send_accumulated_messages(bot, account_id: int, user_id: int):
    import time as _time
    from workers.notification_formatter import format_new_message_notification
    from workers.notification_sender import send_notification

    with get_session_sync() as session:
        rec = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not rec:
            return
        if not getattr(rec, "vacation_accumulate_messages", True):
            return
        raw = rec.vacation_accumulated_messages
        if not raw:
            return
        try:
            messages = json.loads(raw)
        except Exception:
            return
        # Очищаем до отправки, чтобы не повторить после перезапуска.
        rec.vacation_accumulated_messages = None
        session.commit()

    logger.info(f"[{account_id}] vacation: отправляем {len(messages)} накопленных сообщений")
    for msg in messages:
        try:
            text_d, kb_d = format_new_message_notification(
                account_name=msg.get("account_name", ""),
                chat_name=msg["chat_name"],
                message_text=msg["message_text"],
                date_str=msg["date_str"],
                time_str=msg["time_str"],
                chat_id=msg["chat_id"],
                image_name=msg.get("image_name"),
                image_url=msg.get("image_url"),
                is_brief=False,
            )
            text_b, kb_b = format_new_message_notification(
                account_name=msg.get("account_name", ""),
                chat_name=msg["chat_name"],
                message_text=msg["message_text"],
                date_str=msg["date_str"],
                time_str=msg["time_str"],
                chat_id=msg["chat_id"],
                image_name=msg.get("image_name"),
                image_url=msg.get("image_url"),
                is_brief=True,
            )
            send_notification(
                bot, user_id, account_id, "new_message",
                text_d, text_b, kb_d, kb_b,
                image_url=msg.get("image_url"),
            )
            _time.sleep(0.05)
        except Exception as e:
            logger.error(f"[{account_id}] vacation: ошибка отправки накопленного сообщения: {e}")


async def _show_vacation_reply_menu(callback: CallbackQuery, bot: Bot, account_id: int):
    async with get_session() as session:
        result = await session.execute(
            text("""
                SELECT vacation_reply_text, vacation_reply_cooldown,
                       vacation_reply_cooldown_max
                FROM account_settings acs
                WHERE acs.account_id = :id
            """),
            {"id": account_id}
        )
        row = result.fetchone()

    if not row:
        await callback.answer("❌ Настройки не найдены", show_alert=True)
        return

    reply_text, cooldown, cooldown_max = row
    reply_text = reply_text or DEFAULT_VACATION_REPLY_TEXT

    try:
        await callback.message.edit_text(
            _vacation_reply_menu_text(reply_text),
            reply_markup=OtherKeyboards.vacation_reply_text_menu(
                account_id,
                cooldown,
                cooldown_max,
                has_text=True,
                has_custom=_has_custom_standard_template(
                    reply_text,
                    DEFAULT_VACATION_REPLY_TEXT,
                ),
            ),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as e:
        if "message is not modified" not in str(e):
            raise
    await callback.answer()


async def _toggle_vacation_option(callback: CallbackQuery, bot: Bot, account_id: int, field: str):
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if settings:
            setattr(settings, field, not getattr(settings, field))
            session.commit()
            from services.vacation_control import invalidate_vacation_cache
            invalidate_vacation_cache(account_id)
    await _show_vacation_menu(callback, bot, account_id)


async def _start_vacation_reply_text(callback: CallbackQuery, bot: Bot, state: FSMContext, account_id: int):
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        current_text = (
            settings.vacation_reply_text
            if settings and settings.vacation_reply_text
            else DEFAULT_VACATION_REPLY_TEXT
        )

    await state.set_state(VacationSG.waiting_reply_text)
    await state.update_data(account_id=account_id)

    text_msg = "✉️ <b>Текст автоответа</b>"
    if current_text:
        text_msg += (
            "\n\nТекущий текст:\n"
            f"<blockquote><code>{escape(current_text[:500])}</code></blockquote>"
        )
    text_msg += f"\n\n{_vacation_variables_text()}"

    await callback.answer()
    msg = await callback.message.edit_text(
        settings_text(text_msg),
        reply_markup=OtherKeyboards.vacation_reply_cancel(account_id),
    )
    await state.update_data(prompt_message_id=msg.message_id)


async def _process_vacation_reply_text(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    account_id = data.get("account_id")
    prompt_message_id = data.get("prompt_message_id")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        await state.clear()
        return

    reply_text = message.text.strip() if message.text else ""
    if not reply_text:
        if prompt_message_id:
            await bot.edit_message_text(
                "❌ Текст не может быть пустым.",
                chat_id=message.chat.id,
                message_id=prompt_message_id,
                reply_markup=OtherKeyboards.vacation_reply_cancel(account_id)
            )
        else:
            await message.answer("❌ Текст не может быть пустым.")
        return

    cooldown = 24
    cooldown_max = None
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if settings:
            settings.vacation_reply_text = reply_text
            cooldown = settings.vacation_reply_cooldown
            cooldown_max = settings.vacation_reply_cooldown_max
            session.commit()

    await state.clear()

    text_msg = _vacation_reply_menu_text(reply_text)
    kb = OtherKeyboards.vacation_reply_text_menu(
        account_id,
        cooldown,
        cooldown_max,
        has_text=True,
        has_custom=_has_custom_standard_template(
            reply_text,
            DEFAULT_VACATION_REPLY_TEXT,
        ),
    )
    if prompt_message_id:
        await bot.edit_message_text(text_msg, chat_id=message.chat.id, message_id=prompt_message_id,
            reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True)
        )
    else:
        await message.answer(
            text_msg,
            reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True)
        )


async def _show_cooldown_picker(callback: CallbackQuery, bot: Bot, account_id: int):
    async with get_session() as session:
        result = await session.execute(
            text(
                "SELECT vacation_reply_cooldown, vacation_reply_cooldown_max "
                "FROM account_settings WHERE account_id = :id"
            ),
            {"id": account_id}
        )
        row = result.fetchone()
        current, current_max = row if row else (24, None)

    await callback.message.edit_text(
        settings_text("⏱ <b>Колдаун</b>"),
        reply_markup=OtherKeyboards.vacation_cooldown_picker(
            account_id,
            current,
            current_max,
        ),
    )
    await callback.answer()


async def _set_cooldown(callback: CallbackQuery, bot: Bot, account_id: int, hours: int):
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if settings:
            settings.vacation_reply_cooldown = hours
            settings.vacation_reply_cooldown_max = None
            session.commit()
    await callback.message.edit_text(
        settings_text("⏱ <b>Колдаун</b>"),
        reply_markup=OtherKeyboards.vacation_cooldown_picker(
            account_id,
            hours,
            None,
        ),
    )
    await callback.answer()


async def _start_vacation_cooldown_input(
    callback: CallbackQuery,
    state: FSMContext,
    account_id: int,
    *,
    random_range: bool,
):
    await state.set_state(
        VacationSG.waiting_cooldown_random
        if random_range
        else VacationSG.waiting_cooldown_custom
    )
    await state.update_data(
        account_id=account_id,
        prompt_message_id=callback.message.message_id,
    )
    text_msg = (
        "🎲 <b>Случайный колдаун</b>\n\n"
        "⬇️ Отправьте диапазон: <code>3-12</code>"
        if random_range
        else
        "✏️ <b>Свой колдаун</b>\n\n"
        "⬇️ Отправьте количество часов: <code>1-720</code>"
    )
    await callback.message.edit_text(
        settings_text(text_msg),
        reply_markup=OtherKeyboards.vacation_cooldown_cancel(account_id),
    )
    await callback.answer()


async def _process_vacation_cooldown_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    data = await state.get_data()
    account_id = data.get("account_id")
    prompt_message_id = data.get("prompt_message_id")
    current_state = await state.get_state()
    if not account_id:
        await state.clear()
        return

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        if current_state == VacationSG.waiting_cooldown_random.state:
            cooldown, cooldown_max = _parse_vacation_cooldown_range(
                message.text or ""
            )
        else:
            cooldown = int((message.text or "").strip())
            if not 1 <= cooldown <= 720:
                raise ValueError
            cooldown_max = None
    except (TypeError, ValueError):
        error_text = (
            "❌ <b>Неверный формат ввода</b>\n\n"
            + (
                "Формат: <code>3-12</code>"
                if current_state == VacationSG.waiting_cooldown_random.state
                else "Допустимое значение: <code>1-720</code>"
            )
        )
        if prompt_message_id:
            await bot.edit_message_text(
                settings_text(error_text),
                chat_id=message.chat.id,
                message_id=prompt_message_id,
                reply_markup=OtherKeyboards.vacation_cooldown_cancel(account_id),
            )
        else:
            await message.answer(settings_text(error_text))
        return

    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if settings:
            settings.vacation_reply_cooldown = cooldown
            settings.vacation_reply_cooldown_max = cooldown_max
            session.commit()
    await state.clear()

    text_msg = settings_text("⏱ <b>Колдаун</b>")
    keyboard = OtherKeyboards.vacation_cooldown_picker(
        account_id,
        cooldown,
        cooldown_max,
    )
    if prompt_message_id:
        await bot.edit_message_text(
            text_msg,
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=keyboard,
        )
    else:
        await message.answer(text_msg, reply_markup=keyboard)
