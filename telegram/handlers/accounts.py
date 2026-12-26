import asyncio
import html
import logging
from typing import Awaitable, Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message

from database.models import AccountStatus
from services.account_service import AccountService, ProxyInUseError
from services.selected_account import get_selected_account_id, set_selected_account
from services.account_errors import humanize_account_error, humanize_validation_error
from telegram.handlers.onboarding import reveal_main_menu
from telegram.keyboards.inline import AccountKeyboards
from telegram.keyboards.ui import section_separator
from telegram.locales import all_texts, get_strings
from telegram.states import AccountSG, StateData
from telegram.utils import LOADING_EMOJI

logger = logging.getLogger("handlers.accounts")

router = Router()

_account_data_hidden: dict[tuple[int, int], bool] = {}


def is_data_hidden(user_id: int, account_id: int) -> bool:
    return _account_data_hidden.get((user_id, account_id), True)


def set_data_hidden(user_id: int, account_id: int, hidden: bool):
    _account_data_hidden[(user_id, account_id)] = hidden


def _accounts_list_text(accounts: list, s) -> str:
    if not accounts:
        return _account_error_text(
            "Аккаунты не подключены",
            "Добавьте аккаунт FunPay, чтобы бот начал работу.",
            emoji="🔌",
        )
    return s.acc_list_title_one if len(accounts) == 1 else s.acc_list_title_many


_ACCOUNT_DIVIDER = "━━━━━━━━━━━━━"
_CONNECTION_CHECK_DEADLINE = 23

_CHECKING_ACCOUNT_TEXT = "🔍 <b>Проверяем аккаунт...</b>"


async def _await_connection_check(
    check: Awaitable[dict], *, deadline: float = _CONNECTION_CHECK_DEADLINE,
) -> dict:
    try:
        return await asyncio.wait_for(check, timeout=deadline)
    except asyncio.TimeoutError:
        return {"success": False, "error_code": "validation_timeout"}
    except Exception as error:  # the screen shows ⏳ and must not stay so
        logger.error("Проверка подключения прервалась: %s", type(error).__name__)
        return {"success": False, "error_code": "funpay_response"}


def _add_account_key_prompt() -> str:
    return (
        "🔗 <b>Подключение аккаунта</b>\n"
        f"{_ACCOUNT_DIVIDER}\n"
        "🔑 <b>Шаг 1 из 2 · Golden Key</b>\n\n"
        "Golden Key нужен для подключения Module к вашему аккаунту FunPay.\n\n"
        "📋 <b>Как получить ключ:</b>\n"
        '1. Откройте <a href="https://funpay.com/">FunPay.com</a> и войдите в аккаунт.\n'
        '2. Установите расширение <a href="https://chromewebstore.google.com/detail/'
        'cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm">Cookie-Editor</a>.\n'
        "3. Откройте расширение на странице FunPay.\n"
        "4. Найдите <code>golden_key</code> и скопируйте его значение.\n"
        f"{_ACCOUNT_DIVIDER}\n"
        "⬇️ Отправьте Golden Key."
    )


def _add_account_proxy_prompt() -> str:
    return (
        "🔗 <b>Подключение аккаунта</b>\n"
        f"{_ACCOUNT_DIVIDER}\n"
        "🌐 <b>Шаг 2 из 2 · Прокси</b>\n\n"
        "Golden Key получен. Теперь отправьте прокси для этого аккаунта.\n\n"
        "✅ Подходит только обычный IPv4\n"
        "❌ IPv6 и IPv4 Shared не подойдут\n\n"
        "🔌 Поддерживаются: <code>HTTP и SOCKS5</code>\n"
        "📝 Формат: <code>ip:port:login:password</code>\n"
        f"{_ACCOUNT_DIVIDER}\n"
        "⬇️ Отправьте прокси."
    )


def _add_account_loading_text(title: str, description: str) -> str:
    return (
        f"⏳ <b>{title}</b>\n"
        f"{_ACCOUNT_DIVIDER}\n\n"
        f"{description}"
    )


def _add_account_error_text(title: str, description: str) -> str:
    return (
        f"❌ <b>{title}</b>\n"
        f"{section_separator(title)}\n\n"
        f"{description}"
    )


def _account_error_text(title: str, description: str, emoji: str = "❌") -> str:
    return (
        f"{emoji} <b>{title}</b>\n"
        f"{section_separator(title)}\n\n"
        f"{description}"
    )


def _account_not_found_text() -> str:
    return _account_error_text(
        "Аккаунт не найден",
        "Возможно, аккаунт больше недоступен.",
    )


def _account_action_failed_text() -> str:
    return _account_error_text(
        "Действие не выполнено",
        "Не удалось завершить операцию. Повторите попытку немного позже.",
    )


def _proxy_required_text() -> str:
    return _account_error_text(
        "Прокси обязателен",
        "Для работы аккаунта нужен прокси.",
        emoji="🌐",
    )


def _proxy_data_unavailable_text() -> str:
    return _account_error_text(
        "Данные прокси недоступны",
        "Не удалось прочитать сохранённые данные прокси. Добавьте прокси заново.",
        emoji="⚠️",
    )


def _proxy_in_use_text(error: ProxyInUseError) -> str:
    title = "Прокси уже занят"
    account_line = ""
    if error.username:
        account_line = f"👤 Аккаунт: <b>{html.escape(error.username)}</b>\n\n"
    return (
        f"🚫 <b>{title}</b>\n"
        f"{section_separator(title)}\n\n"
        "Этот прокси уже используется другим аккаунтом FunPay в Module.\n\n"
        + account_line
        + f"{section_separator(title)}\n"
        "⬇️ Отправьте другой прокси."
    )


def _account_connection_conflict_text(error: Exception | str) -> str:
    if isinstance(error, ProxyInUseError):
        return _proxy_in_use_text(error)
    raw = str(error)
    if "другому пользователю Telegram" in raw:
        return _account_error_text(
            "Аккаунт уже используется",
            "Данный аккаунт привязан к другому пользователю Telegram.\n\n"
            "Если вы потеряли доступ к прежнему профилю, обратитесь в поддержку.",
            emoji="🔒",
        )
    if "уже подключён" in raw:
        return _account_error_text(
            "Аккаунт уже подключён",
            "Данный аккаунт уже добавлен в модуль.",
        )
    return _account_error_text("Аккаунт не подключён", html.escape(raw))


def _add_account_success_text(username_link: str, masked_proxy: str) -> str:
    return (
        "✅ <b>Аккаунт подключён</b>\n"
        f"{_ACCOUNT_DIVIDER}\n\n"
        f"👤 Аккаунт: {username_link}\n"
        f"🌐 Прокси: <code>{html.escape(masked_proxy)}</code>"
    )


@router.message(F.text.func(lambda t: t in all_texts('mm_accounts')))
async def handle_my_accounts(message: Message, bot: Bot, state: FSMContext):
    await _show_accounts_list(message, bot)


@router.message(AccountSG.waiting_golden_key)
async def handle_golden_key_input(message: Message, bot: Bot, state: FSMContext):
    await _process_golden_key(message, bot, state)


@router.message(AccountSG.waiting_proxy)
async def handle_proxy_input(message: Message, bot: Bot, state: FSMContext, **kwargs):
    await _process_proxy(message, bot, state, kwargs.get("worker_manager"))


@router.message(AccountSG.waiting_new_golden_key)
async def handle_new_key_input(message: Message, bot: Bot, state: FSMContext, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    await _process_new_golden_key(message, bot, state, worker_manager)


@router.message(AccountSG.waiting_new_proxy)
async def handle_new_proxy_input(message: Message, bot: Bot, state: FSMContext, **kwargs):
    worker_manager = kwargs.get("worker_manager")
    await _process_new_proxy(message, bot, state, worker_manager)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_ACCOUNT}:"))
async def handle_select_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _show_account_card(callback, bot, state)


def _offer_select(user_id: int, account_id: int) -> bool:
    from database.models import FunPayAccount
    from database.session import get_session_sync

    try:
        with get_session_sync() as session:
            count = session.query(FunPayAccount.id).filter_by(user_id=user_id).count()
        return count > 1 and get_selected_account_id(user_id) != account_id
    except Exception as error:  # noqa: BLE001 - the card must open even if this check fails
        logger.debug("select button check failed: %s", type(error).__name__)
        return False


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_PIN}:"))
async def handle_pin_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    try:
        account_id = int((callback.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        return
    if await asyncio.to_thread(set_selected_account, callback.from_user.id, account_id):
        await _back_to_accounts_list(callback, bot, state)


@router.callback_query(F.data == AccountKeyboards.PREFIX_ADD)
async def handle_add_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _start_add_account(callback, bot, state)


@router.callback_query(F.data == AccountKeyboards.PREFIX_BACK_LIST)
async def handle_back_to_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _back_to_accounts_list(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:"))
async def handle_back_to_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _show_account_card(callback, bot, state)


@router.callback_query(F.data == AccountKeyboards.PREFIX_CANCEL)
async def handle_cancel(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _cancel_action(callback, bot, state)


@router.callback_query(F.data == AccountKeyboards.PREFIX_SKIP_PROXY)
async def handle_skip_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    await callback.answer(s.acc_proxy_required, show_alert=True)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CHANGE_KEY}:"))
async def handle_change_key(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _start_change_key(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CHANGE_PROXY}:"))
async def handle_manage_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _show_proxy_menu(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_EDIT_PROXY}:"))
async def handle_edit_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _start_edit_proxy(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_DELETE_PROXY}:"))
async def handle_delete_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    await callback.answer(s.acc_proxy_required, show_alert=True)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CONFIRM_DELETE_PROXY}:"))
async def handle_confirm_delete_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    s = get_strings(callback.from_user.id)
    await callback.answer(s.acc_proxy_required, show_alert=True)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CHECK_PROXY}:"))
async def handle_check_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    await callback.answer()
    worker_manager = kwargs.get("worker_manager")
    await _check_proxy_only(callback, bot, state, worker_manager)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CHECK}:"))
async def handle_check_account(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    worker_manager=None,
):
    await callback.answer()
    await _check_account(callback, bot, state, worker_manager=worker_manager)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_PAUSE}:"))
async def handle_pause_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _show_pause_confirm(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CONFIRM_PAUSE}:"))
async def handle_confirm_pause(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    await callback.answer()
    worker_manager = kwargs.get("worker_manager")
    await _set_pause_state(callback, bot, state, worker_manager, paused=True)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_RESUME}:"))
async def handle_resume_account(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    await callback.answer()
    worker_manager = kwargs.get("worker_manager")
    await _set_pause_state(callback, bot, state, worker_manager, paused=False)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_DELETE}:"))
async def handle_delete_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _show_delete_confirm(callback, bot, state)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_CONFIRM_DELETE}:"))
async def handle_confirm_delete(callback: CallbackQuery, bot: Bot, state: FSMContext, **kwargs):
    await callback.answer()
    worker_manager = kwargs.get("worker_manager")
    await _delete_account(callback, bot, state, worker_manager)


@router.callback_query(F.data.startswith(f"{AccountKeyboards.PREFIX_TOGGLE_DATA}:"))
async def handle_toggle_data(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    await _toggle_data_visibility(callback, bot, state)


async def _show_accounts_list(message: Message, bot: Bot):
    user_id = message.from_user.id
    s = get_strings(user_id)

    await AccountService.get_or_create_user(
        telegram_id=user_id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )

    accounts = await AccountService.get_user_accounts(user_id)
    text = _accounts_list_text(accounts, s)

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=AccountKeyboards.accounts_list(
            accounts, s=s, selected_id=await asyncio.to_thread(get_selected_account_id, user_id),
        ),
    )


async def _back_to_accounts_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.clear()
    accounts = await AccountService.get_user_accounts(user_id)
    text = _accounts_list_text(accounts, s)

    await callback.message.edit_text(
        text,
        parse_mode="HTML",
        reply_markup=AccountKeyboards.accounts_list(
            accounts, s=s, selected_id=await asyncio.to_thread(get_selected_account_id, user_id),
        ),
    )


async def _show_account_card(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    data_hidden: bool = None,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.clear()

    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    if data_hidden is None:
        data_hidden = is_data_hidden(user_id, account_id)

    from datetime import timedelta, timezone
    tz_moscow = timezone(timedelta(hours=3))

    def _as_utc(value):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

    if account.created_at:
        created_local = account.created_at.replace(tzinfo=timezone.utc).astimezone(tz_moscow)
        created_date = created_local.strftime("%d.%m.%Y %H:%M")
    else:
        created_date = "—"

    if account.last_checked_at:
        checked_local = _as_utc(account.last_checked_at).astimezone(tz_moscow)
        last_checked = checked_local.strftime("%d.%m.%Y %H:%M")
    else:
        last_checked = s.delay_none

    status_map = {
        AccountStatus.ACTIVE: ("🟢", "Активен"),
        AccountStatus.WARNING: ("🟡", "Предупреждение"),
        AccountStatus.ERROR: ("🔴", "Ошибка"),
        AccountStatus.PAUSED: ("🔵", "Приостановлен"),
    }
    emoji, status_text = status_map.get(account.status, ("❓", "Неизвестно"))

    if account.proxy_encrypted and not data_hidden:
        from services.encryption_service import get_encryption_service
        try:
            proxy = get_encryption_service().decrypt(account.proxy_encrypted)
            display_proxy = html.escape(proxy)
        except ValueError:
            logger.warning("Не удалось прочитать прокси аккаунта %s", account_id)
            display_proxy = "Требуется замена"
    elif account.proxy_encrypted:
        display_proxy = AccountService.get_masked_proxy("configured")
    else:
        display_proxy = "Не установлен"

    funpay_url = f"https://funpay.com/users/{account.funpay_user_id}/" if account.funpay_user_id else None
    safe_username = html.escape(account.username)
    username_link = f'<a href="{funpay_url}">{safe_username}</a>' if funpay_url else safe_username

    reason_line = ""
    if account.status_message and account.status != AccountStatus.PAUSED:
        reason = humanize_account_error(account.status_message)
        reason_line = f"\n⚠️ Причина: <code>{html.escape(reason)}</code>"

    text = (
        f"👤 Аккаунт: {username_link}\n"
        f"{emoji} Статус: <code>{status_text}</code>"
        f"{reason_line}\n"
        "━━━━━━━━━━━━━\n"
        f"🌐 Прокси: <code>{display_proxy}</code>\n"
        "━━━━━━━━━━━━━\n"
        f"🗓 Подключён: <code>{created_date.replace(' ', ' в ')}</code>\n"
        f"🔄 Проверен: <code>{last_checked.replace(' ', ' в ') if last_checked != s.delay_none else last_checked}</code>"
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.account_card(
            account, data_hidden, s=s,
            show_select=await asyncio.to_thread(_offer_select, user_id, account.id),
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _toggle_data_visibility(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    account_id = int(parts[1])
    current_hidden = int(parts[2]) == 1
    source = parts[3] if len(parts) > 3 else "account"

    new_hidden = not current_hidden
    set_data_hidden(user_id, account_id, new_hidden)

    class _FakeCallback:
        def __init__(self, original, new_data):
            self._orig = original
            self.data = new_data
            self.from_user = original.from_user
            self.message = original.message
            self.id = original.id

    if source == "proxy":
        fake_cb = _FakeCallback(
            callback,
            f"{AccountKeyboards.PREFIX_CHANGE_PROXY}:{account_id}",
        )
        await _show_proxy_menu(fake_cb, bot, state)
    else:
        fake_cb = _FakeCallback(callback, f"{AccountKeyboards.PREFIX_ACCOUNT}:{account_id}")
        await _show_account_card(fake_cb, bot, state, data_hidden=new_hidden)


async def _start_add_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.set_state(AccountSG.waiting_golden_key)
    await state.update_data(prompt_msg_id=callback.message.message_id)

    await callback.message.edit_text(
        _add_account_key_prompt(),
        reply_markup=AccountKeyboards.add_account_cancel(s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _process_golden_key(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    golden_key = (message.text or "").strip()
    state_data = await state.get_data()
    prompt_msg_id = state_data.get("prompt_msg_id")

    # Сообщение с ключом удаляем.
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception as error:
        logger.debug("Optional operation failed: %s", type(error).__name__)

    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                _add_account_loading_text(
                    "Сохраняем Golden Key",
                    "Подготавливаем следующий шаг подключения.",
                ),
                chat_id=message.chat.id, message_id=prompt_msg_id, parse_mode="HTML"
            )
        except Exception as error:
            logger.debug(
                "Не удалось обновить сообщение проверки Golden Key: %s",
                type(error).__name__,
            )
            prompt_msg_id = None

    if not prompt_msg_id:
        checking_msg = await bot.send_message(
            user_id,
            _add_account_loading_text(
                "Сохраняем Golden Key",
                "Подготавливаем следующий шаг подключения.",
            ),
            parse_mode="HTML"
        )
        prompt_msg_id = checking_msg.message_id

    if golden_key:
        await state.set_state(AccountSG.waiting_proxy)
        await state.update_data(**{
            StateData.GOLDEN_KEY: golden_key,
            "prompt_msg_id": prompt_msg_id,
        })

        await bot.edit_message_text(
            _add_account_proxy_prompt(),
            chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.add_account_proxy_step(s=s),
            parse_mode="HTML",
        )
    else:
        text = _add_account_error_text(
            "Golden Key не получен",
            "Сообщение оказалось пустым. Отправьте ключ ещё раз или начните "
            "подключение заново.",
        )

        await bot.edit_message_text(
            text, chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.connection_error(s=s),
            parse_mode="HTML",
        )


async def _process_proxy(
    message: Message,
    bot: Bot,
    state: FSMContext,
    worker_manager=None,
):
    user_id = message.from_user.id
    s = get_strings(user_id)
    proxy_string = (message.text or "").strip()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception as error:
        logger.debug("Optional operation failed: %s", type(error).__name__)

    state_data = await state.get_data()
    golden_key = state_data.get(StateData.GOLDEN_KEY)
    prompt_msg_id = state_data.get("prompt_msg_id")

    if not golden_key:
        await bot.send_message(
            user_id,
            _account_action_failed_text(),
            parse_mode="HTML",
        )
        await state.clear()
        return

    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                _CHECKING_ACCOUNT_TEXT,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                parse_mode="HTML",
            )
        except Exception as error:
            logger.debug(
                "Не удалось обновить сообщение повторной проверки Golden Key: %s",
                type(error).__name__,
            )
            prompt_msg_id = None

    if not prompt_msg_id:
        checking_msg = await bot.send_message(
            user_id,
            _CHECKING_ACCOUNT_TEXT,
            parse_mode="HTML",
        )
        prompt_msg_id = checking_msg.message_id

    if prompt_msg_id != state_data.get("prompt_msg_id"):
        await state.update_data(prompt_msg_id=prompt_msg_id)

    try:
        await AccountService.ensure_proxy_is_free(proxy_string, user_id)
    except ProxyInUseError as error:
        await bot.edit_message_text(
            _proxy_in_use_text(error), chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.add_account_proxy_error(s=s),
            parse_mode="HTML",
        )
        return

    result = await _await_connection_check(asyncio.to_thread(
        AccountService.validate_golden_key,
        golden_key,
        proxy_string,
    ))
    if result["success"] and not result.get("username"):
        result = {"success": False, "error_code": "funpay_response", "transport_ok": True}

    if result["success"]:
        working_proxy = result.get("working_proxy", proxy_string)

        await _finish_add_account_with_result(
            message.chat.id,
            prompt_msg_id,
            bot,
            user_id,
            working_proxy,
            result,
            state,
            worker_manager,
        )
    else:
        error = humanize_validation_error(result)
        if result.get("error_code") == "funpay_auth":
            # The user may have left with /start while the check was running.
            if await state.get_state() == AccountSG.waiting_proxy.state:
                await state.update_data(**{StateData.GOLDEN_KEY: None})
                await state.set_state(AccountSG.waiting_golden_key)
            next_step = "Отправьте новый Golden Key."
        else:
            next_step = "Проверьте данные и повторите подключение."
        text = _add_account_error_text(
            "Аккаунт не подключён",
            "Не удалось проверить <b>Golden Key</b> или <b>прокси</b>.\n\n"
            f"⚠️ Причина: <code>{html.escape(error)}</code>\n"
            f"{section_separator('Аккаунт не подключён')}\n"
            f"{next_step}",
        )

        await bot.edit_message_text(
            text, chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.add_account_proxy_error(s=s),
            parse_mode="HTML",
        )


async def _finish_add_account(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    proxy_string: Optional[str],
    worker_manager=None,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    state_data = await state.get_data()
    golden_key = state_data.get(StateData.GOLDEN_KEY)
    username = state_data.get(StateData.USERNAME)
    funpay_id = state_data.get(StateData.FUNPAY_ID)

    if not proxy_string:
        await callback.message.edit_text(
            _proxy_required_text(),
            reply_markup=AccountKeyboards.add_account_proxy_step(s=s),
            parse_mode="HTML",
        )
        await state.set_state(AccountSG.waiting_proxy)
        return

    if not golden_key or not username:
        await callback.answer(
            "Не удалось выполнить действие. Повторите позже.",
            show_alert=True,
        )
        await state.clear()
        return

    try:
        account = await AccountService.add_account(
            telegram_id=user_id,
            golden_key=golden_key,
            username=username,
            funpay_user_id=funpay_id,
            proxy_string=proxy_string,
        )
    except ValueError as e:
        await callback.message.edit_text(
            _account_connection_conflict_text(e),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        await callback.answer()
        await state.clear()
        return

    await state.clear()

    if worker_manager is not None:
        try:
            await asyncio.to_thread(worker_manager.restart_account, account.id)
        except Exception:
            logger.exception(
                "Не удалось запустить воркеры после подключения аккаунта %s",
                account.id,
            )

    masked_proxy = AccountService.get_masked_proxy(proxy_string) if proxy_string else s.delay_none

    funpay_url = f"https://funpay.com/users/{funpay_id}/" if funpay_id else None
    safe_username = html.escape(str(username or "FunPay"))
    username_link = f'<a href="{funpay_url}">{safe_username}</a>' if funpay_url else safe_username

    await callback.message.edit_text(
        _add_account_success_text(username_link, masked_proxy),
        reply_markup=AccountKeyboards.account_connected(account.id, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _finish_add_account_with_result(
    chat_id: int,
    message_id: int,
    bot: Bot,
    user_id: int,
    proxy_string: str,
    result: dict,
    state: FSMContext,
    worker_manager=None,
):
    s = get_strings(user_id)
    state_data = await state.get_data()
    golden_key = state_data.get(StateData.GOLDEN_KEY)
    username = result["username"]
    funpay_id = result.get("funpay_id")

    try:
        account = await AccountService.add_account(
            telegram_id=user_id,
            golden_key=golden_key,
            username=username,
            funpay_user_id=funpay_id,
            proxy_string=proxy_string,
        )
    except ValueError as e:
        await bot.edit_message_text(
            _account_connection_conflict_text(e),
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        await state.clear()
        return

    await state.clear()

    if worker_manager is not None:
        try:
            await asyncio.to_thread(worker_manager.restart_account, account.id)
        except Exception:
            logger.exception(
                "Не удалось запустить воркеры после подключения аккаунта %s",
                account.id,
            )

    masked_proxy = AccountService.get_masked_proxy(proxy_string)

    funpay_url = f"https://funpay.com/users/{funpay_id}/" if funpay_id else None
    safe_username = html.escape(str(username or "FunPay"))
    username_link = f'<a href="{funpay_url}">{safe_username}</a>' if funpay_url else safe_username

    await bot.edit_message_text(
        _add_account_success_text(username_link, masked_proxy),
        chat_id=chat_id,
        message_id=message_id,
        reply_markup=AccountKeyboards.account_connected(account.id, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _start_change_key(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    if not account.proxy_encrypted:
        await callback.message.edit_text(
            _proxy_required_text(),
            reply_markup=AccountKeyboards.manage_proxy(account_id, has_proxy=False, s=s),
            parse_mode="HTML",
        )
        return

    await state.set_state(AccountSG.waiting_new_golden_key)
    await state.update_data(**{
        StateData.ACCOUNT_ID: account_id,
        "prompt_msg_id": callback.message.message_id,
    })

    text = (
        "🔑 <b>Golden Key</b>\n"
        f"{section_separator('Golden Key')}\n\n"
        "Отправьте новый Golden Key."
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.change_key_cancel(account_id, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _process_new_golden_key(message: Message, bot: Bot, state: FSMContext, worker_manager=None):
    user_id = message.from_user.id
    s = get_strings(user_id)
    new_key = (message.text or "").strip()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception as error:
        logger.debug("Optional operation failed: %s", type(error).__name__)

    state_data = await state.get_data()
    account_id = state_data.get(StateData.ACCOUNT_ID)
    prompt_msg_id = state_data.get("prompt_msg_id")

    if not account_id:
        await bot.send_message(
            user_id,
            _account_action_failed_text(),
            parse_mode="HTML",
        )
        await state.clear()
        return

    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                LOADING_EMOJI,
                chat_id=message.chat.id, message_id=prompt_msg_id, parse_mode="HTML"
            )
        except Exception as error:
            logger.debug(
                "Не удалось обновить сообщение проверки прокси: %s",
                type(error).__name__,
            )
            prompt_msg_id = None

    if not prompt_msg_id:
        msg = await bot.send_message(
            user_id, LOADING_EMOJI, parse_mode="HTML"
        )
        prompt_msg_id = msg.message_id

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await bot.edit_message_text(
            _account_not_found_text(),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        await state.clear()
        return

    if account.proxy_encrypted:
        from services.encryption_service import get_encryption_service
        encryption = get_encryption_service()
        proxy_string = encryption.decrypt(account.proxy_encrypted)
    else:
        await bot.edit_message_text(
            _proxy_required_text(),
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.manage_proxy(account_id, has_proxy=False, s=s),
            parse_mode="HTML",
        )
        await state.clear()
        return

    result = await _await_connection_check(asyncio.to_thread(
        AccountService.validate_golden_key,
        new_key,
        proxy_string,
    ))

    if result["success"]:
        safe_username = html.escape(result.get("username") or account.username)
        username_link = safe_username
        if account.funpay_user_id:
            funpay_url = f"https://funpay.com/users/{account.funpay_user_id}/"
            username_link = f'<a href="{funpay_url}">{safe_username}</a>'

        old_status = account.status if account else AccountStatus.ERROR

        try:
            updated_account = await AccountService.update_golden_key(
                account_id,
                user_id,
                new_key,
                verified_funpay_user_id=result.get("funpay_id"),
                verified_username=result.get("username"),
            )
        except ValueError as exc:
            await bot.edit_message_text(
                _account_error_text(
                    "Golden Key не сохранён",
                    html.escape(str(exc)),
                ),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=AccountKeyboards.change_key_cancel(account_id, s=s),
                parse_mode="HTML",
            )
            return
        if updated_account is None:
            await bot.edit_message_text(
                _account_not_found_text(),
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=AccountKeyboards.back_to_list(s=s),
                parse_mode="HTML",
            )
            await state.clear()
            return

        base_success_text = (
            f"✅ Golden Key успешно обновлён!\n\n"
            f"👤 Аккаунт: {username_link}\n"
            f"🟢 Статус: Авторизация пройдена, бот работает!"
        )

        await bot.edit_message_text(
            base_success_text,
            chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.check_result(account_id, s=s),
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

        if worker_manager:
            try:
                # Перезапуск идёт десятки секунд: не в цикле событий.
                await asyncio.to_thread(worker_manager.restart_account, account_id)
                logger.info(f"Воркеры для аккаунта {account_id} перезапущены после обновления ключа")

                if old_status == AccountStatus.ERROR:
                    from workers.notification_formatter import format_account_restored_notification
                    from workers.notification_sender import send_notification

                    from services.timezone_defaults import account_now

                    now = account_now(account_id)
                    date_str = now.strftime('%d.%m.%Y')
                    time_str = now.strftime('%H:%M')

                    text_detailed, kb_detailed = format_account_restored_notification(
                        account_name=result.get('username', account.username),
                        downtime_minutes=0,
                        date_str=date_str,
                        time_str=time_str,
                        is_brief=False,
                    )

                    text_brief, kb_brief = format_account_restored_notification(
                        account_name=result.get('username', account.username),
                        downtime_minutes=0,
                        date_str=date_str,
                        time_str=time_str,
                        is_brief=True,
                    )

                    send_notification(
                        bot, user_id, account_id, "account_restored",
                        text_detailed,
                        text_brief,
                        kb_detailed,
                        kb_brief,
                    )
            except Exception as e:
                logger.error(f"Ошибка перезапуска воркеров для аккаунта {account_id}: {e}")

        await state.clear()
    else:
        error = humanize_validation_error(result)
        text = _account_error_text(
            "Golden Key не сохранён",
            "Не удалось проверить новый ключ.\n\n"
            f"⚠️ Причина: <code>{html.escape(error)}</code>",
        )

        await bot.edit_message_text(
            text, chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.change_key_cancel(account_id, s=s),
            parse_mode="HTML",
        )


async def _show_proxy_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    await state.clear()
    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    data_hidden = is_data_hidden(user_id, account_id)
    if account.proxy_encrypted and not data_hidden:
        from services.encryption_service import get_encryption_service
        try:
            proxy = get_encryption_service().decrypt(account.proxy_encrypted)
            display_proxy = html.escape(proxy)
        except ValueError:
            logger.warning("Не удалось прочитать прокси аккаунта %s", account_id)
            await callback.message.edit_text(
                _proxy_data_unavailable_text(),
                reply_markup=AccountKeyboards.manage_proxy(
                    account_id,
                    has_proxy=True,
                    s=s,
                ),
                parse_mode="HTML",
            )
            return
    elif account.proxy_encrypted:
        display_proxy = AccountService.get_masked_proxy("configured")
    else:
        display_proxy = "Не установлен"

    has_proxy = account.proxy_encrypted is not None

    text = (
        f"🌐 Управление прокси\n"
        f"{_ACCOUNT_DIVIDER}\n\n"
        f"Текущий прокси: <code>{display_proxy}</code>"
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.manage_proxy(
            account_id,
            has_proxy,
            s=s,
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _start_edit_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    await state.set_state(AccountSG.waiting_new_proxy)
    await state.update_data(**{
        StateData.ACCOUNT_ID: account_id,
        "prompt_msg_id": callback.message.message_id,
    })

    is_new_proxy = not account.proxy_encrypted

    action = "Добавление прокси" if is_new_proxy else "Обновление прокси"
    text = (
        f"🌐 <b>{action}</b>\n"
        f"{section_separator(action)}\n\n"
        "Поддерживаются <code>HTTP</code> и <code>SOCKS5</code>.\n\n"
        "📝 Формат: <code>ip:port:login:password</code>\n"
        f"{section_separator(action)}\n\n"
        "Отправьте новый прокси."
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.proxy_edit_cancel(account_id, s=s),
        parse_mode="HTML",
    )


async def _process_new_proxy(message: Message, bot: Bot, state: FSMContext, worker_manager=None):
    user_id = message.from_user.id
    s = get_strings(user_id)
    proxy_string = (message.text or "").strip()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception as error:
        logger.debug("Optional operation failed: %s", type(error).__name__)

    state_data = await state.get_data()
    account_id = state_data.get(StateData.ACCOUNT_ID)
    prompt_msg_id = state_data.get("prompt_msg_id")

    if not account_id:
        await bot.send_message(
            user_id,
            _account_action_failed_text(),
            parse_mode="HTML",
        )
        await state.clear()
        return

    if prompt_msg_id:
        try:
            await bot.edit_message_text(
                LOADING_EMOJI,
                chat_id=message.chat.id, message_id=prompt_msg_id, parse_mode="HTML"
            )
        except Exception as error:
            logger.debug(
                "Не удалось обновить сообщение замены прокси: %s",
                type(error).__name__,
            )
            prompt_msg_id = None

    if not prompt_msg_id:
        msg = await bot.send_message(
            user_id, LOADING_EMOJI, parse_mode="HTML"
        )
        prompt_msg_id = msg.message_id

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await bot.edit_message_text(
            _account_not_found_text(),
            chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        await state.clear()
        return

    try:
        await AccountService.ensure_proxy_is_free(
            proxy_string, user_id, exclude_account_id=account_id,
        )
    except ProxyInUseError as error:
        await bot.edit_message_text(
            _proxy_in_use_text(error), chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.proxy_edit_cancel(account_id, s=s),
            parse_mode="HTML",
        )
        return

    from services.encryption_service import get_encryption_service
    encryption = get_encryption_service()
    golden_key = encryption.decrypt(account.golden_key_encrypted)

    result = await _await_connection_check(asyncio.to_thread(
        AccountService.validate_golden_key,
        golden_key,
        proxy_string,
    ))

    if result["success"]:
        working_proxy = result.get("working_proxy", proxy_string)
        protocol = result.get("protocol", "socks5").upper()

        is_new_proxy = not account.proxy_encrypted

        await AccountService.update_proxy(account_id, user_id, working_proxy)
        masked_proxy = AccountService.get_masked_proxy(working_proxy)

        funpay_url = f"https://funpay.com/users/{account.funpay_user_id}/" if account.funpay_user_id else None
        username_link = f'<a href="{funpay_url}">{account.username}</a>' if funpay_url else account.username

        action_text = "добавлен" if is_new_proxy else "обновлён"

        base_success_text = (
            f"✅ Прокси успешно {action_text}!\n\n"
            f"👤 Аккаунт: {username_link}\n"
            f"📡 Протокол: <code>{protocol}</code>\n"
            f"🌐 {'Адрес' if is_new_proxy else 'Новый адрес'}: <code>{masked_proxy}</code>"
        )

        await bot.edit_message_text(
            base_success_text,
            chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.check_result(account_id, s=s),
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

        if worker_manager:
            try:
                await asyncio.to_thread(worker_manager.restart_account, account_id)
            except Exception as e:
                logger.error(f"Ошибка перезапуска воркеров: {e}")

        await state.clear()
    else:
        error = humanize_validation_error(result)
        description = (
            "Ответ FunPay получен. Вход в аккаунт не подтверждён.\n\n"
            if result.get("transport_ok")
            else "Не удалось подключить этот прокси.\n\n"
        )
        text = _account_error_text(
            "Прокси не сохранён",
            description + f"⚠️ Причина: <code>{html.escape(error)}</code>",
        )

        await bot.edit_message_text(
            text, chat_id=message.chat.id, message_id=prompt_msg_id,
            reply_markup=AccountKeyboards.proxy_edit_cancel(account_id, s=s),
            parse_mode="HTML",
        )


async def _show_delete_proxy_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    text = (
        "⚠️ Удаление прокси\n\n"
        "Вы уверены, что хотите удалить прокси?\n\n"
        "Аккаунт продолжит работу через основной IP-адрес."
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.delete_proxy_confirm(account_id, s=s),
        parse_mode="HTML",
    )


async def _delete_proxy(callback: CallbackQuery, bot: Bot, state: FSMContext, worker_manager=None):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    await callback.message.edit_text(
        _proxy_required_text(),
        reply_markup=AccountKeyboards.manage_proxy(account_id, has_proxy=True, s=s),
        parse_mode="HTML",
    )


async def _check_account(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    worker_manager=None,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    await callback.message.edit_text(
        LOADING_EMOJI,
        parse_mode="HTML"
    )

    result = await AccountService.check_account(account_id, user_id)

    if worker_manager is not None:
        try:
            await asyncio.to_thread(worker_manager.restart_account, account_id)
        except Exception:
            logger.exception(
                "Не удалось синхронизировать воркеры после проверки аккаунта %s",
                account_id,
            )

    if result["success"]:
        account = result.get("account")
        username = result.get("username", account.username if account else "—")
        ping = result.get("ping_ms", 0)

        real_ip = result.get("ip", "Неизвестно")

        account_obj = result.get("account")
        funpay_id = account_obj.funpay_user_id if account_obj else None
        funpay_url = f"https://funpay.com/users/{funpay_id}/" if funpay_id else None
        safe_username = html.escape(str(username))
        username_link = (
            f'<a href="{funpay_url}">{safe_username}</a>'
            if funpay_url
            else safe_username
        )
        safe_real_ip = html.escape(str(real_ip))

        text = (
            "🟢 <b>Аккаунт работает</b>\n"
            f"{section_separator('Аккаунт работает')}\n\n"
            "👤 <b>FunPay-профиль</b>\n\n"
            f"Никнейм: {username_link}\n"
            "Golden Key: <code>активен</code>\n\n"
            "🌐 <b>Подключение</b>\n\n"
            "Прокси: <code>работает</code>\n"
            f"IP-адрес: <code>{safe_real_ip}</code>\n"
            f"Отклик: <code>{ping} мс</code>"
        )
    elif result.get("error_code"):
        error = humanize_validation_error(result)
        text = _account_error_text(
            "Проверка аккаунта не пройдена",
            f"⚠️ Причина: <code>{html.escape(error)}</code>",
        )
        result_keyboard = AccountKeyboards.check_result(account_id, s=s)
    else:
        from datetime import datetime, timedelta, timezone
        from workers.notification_formatter import format_account_down_notification

        account = result.get("account")
        account_name = account.username if account else "Аккаунт"
        now = datetime.now(timezone(timedelta(hours=3)))
        text, result_keyboard = format_account_down_notification(
            account_name,
            "Аккаунт недоступен.",
            now.strftime("%d.%m.%Y"),
            now.strftime("%H:%M"),
        )

    await callback.message.edit_text(
        text,
        reply_markup=(
            AccountKeyboards.check_result(account_id, s=s)
            if result["success"]
            else result_keyboard
        ),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _check_proxy_only(callback: CallbackQuery, bot: Bot, state: FSMContext, worker_manager=None):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    await callback.message.edit_text(
        LOADING_EMOJI,
        parse_mode="HTML"
    )

    from services.encryption_service import get_encryption_service
    encryption = get_encryption_service()

    if not account.proxy_encrypted:
        text = _account_error_text(
            "Прокси не установлен",
            "Добавьте прокси, чтобы аккаунт мог подключиться к FunPay.",
            emoji="🌐",
        )
        await callback.message.edit_text(
            text,
            reply_markup=AccountKeyboards.manage_proxy(account_id, has_proxy=False, s=s),
            parse_mode="HTML",
        )
        return

    proxy_string = encryption.decrypt(account.proxy_encrypted)
    golden_key = encryption.decrypt(account.golden_key_encrypted)

    from funpay_api.account import try_connect_with_proxy

    result = await _await_connection_check(
        asyncio.to_thread(
            try_connect_with_proxy,
            golden_key,
            proxy_string,
            timeout=8,
            attempts=3,
            ip_timeout=2,
        ),
        deadline=11,
    )
    ping_ms = result.get("ping_ms") or 0

    if result["success"]:
        protocol = result.get("protocol", "socks5").upper()
        working_proxy = result.get("working_proxy", proxy_string)
        display_proxy = (
            AccountService.get_masked_proxy(working_proxy)
            if is_data_hidden(user_id, account_id)
            else working_proxy
        )
        safe_proxy = html.escape(str(display_proxy))
        safe_protocol = html.escape(str(protocol))

        if working_proxy != proxy_string:
            await AccountService.update_proxy(account_id, user_id, working_proxy)

            if worker_manager:
                try:
                    await asyncio.to_thread(worker_manager.restart_account, account_id)
                except Exception as e:
                    logger.error(f"Ошибка перезапуска воркеров: {e}")

        protocol_suffix = " (обновлён)" if working_proxy != proxy_string else ""
        text = (
            "🟢 <b>Прокси работает</b>\n"
            f"{section_separator('Прокси работает')}\n\n"
            "🌐 <b>Данные подключения</b>\n\n"
            f"Адрес: <code>{safe_proxy}</code>\n"
            f"Протокол: <code>{safe_protocol}</code>{protocol_suffix}\n"
            f"Отклик: <code>{ping_ms} мс</code>"
        )
    else:
        error = humanize_validation_error(result)
        reached_funpay = result.get("transport_ok")
        title = "Прокси подключился к FunPay" if reached_funpay else "Прокси не отвечает"
        description = (
            "Ответ FunPay получен. Вход в аккаунт не подтверждён.\n\n"
            if reached_funpay
            else "Не удалось подключить этот прокси.\n\n"
        )
        text = _account_error_text(
            title,
            description + f"⚠️ Причина: <code>{html.escape(error)}</code>",
        )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.manage_proxy(account_id, has_proxy=True, s=s),
        parse_mode="HTML",
    )


async def _show_pause_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    text = (
        "⏸ <b>Приостановить аккаунт</b>\n"
        f"{section_separator('Приостановить аккаунт')}\n\n"
        "Все действия бота для данного аккаунта будут остановлены.\n\n"
        "Возобновить работу можно в любой момент."
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.pause_confirm(account_id, s=s),
        parse_mode="HTML",
    )


async def _set_pause_state(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
    worker_manager=None,
    *,
    paused: bool,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    account = await AccountService.set_paused(account_id, user_id, paused=paused)

    if account and worker_manager:
        try:
            await asyncio.to_thread(worker_manager.restart_account, account_id)
        except Exception as e:
            logger.error(f"Ошибка перезапуска воркеров для аккаунта {account_id}: {e}")

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    account_callback = callback.model_copy(
        update={"data": f"{AccountKeyboards.PREFIX_ACCOUNT}:{account_id}"}
    )
    await _show_account_card(account_callback, bot, state)


async def _show_delete_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)

    if not account:
        await callback.message.edit_text(
            _account_not_found_text(),
            reply_markup=AccountKeyboards.back_to_list(s=s),
            parse_mode="HTML",
        )
        return

    text = (
        "⚠️ <b>Удаление аккаунта</b>\n"
        f"{section_separator('Удаление аккаунта')}\n\n"
        "Вы действительно хотите удалить этот аккаунт?\n\n"
        "Это действие необратимо."
    )

    await callback.message.edit_text(
        text,
        reply_markup=AccountKeyboards.delete_confirm(account_id, s=s),
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _delete_account(callback: CallbackQuery, bot: Bot, state: FSMContext, worker_manager=None):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])

    deleted = await AccountService.delete_account(account_id, user_id)

    if deleted:
        _account_data_hidden.pop((user_id, account_id), None)
        if worker_manager:
            try:
                await asyncio.to_thread(worker_manager.restart_account, account_id)
            except Exception as e:
                logger.error(f"Ошибка остановки воркеров аккаунта {account_id}: {e}")

        await _back_to_accounts_list(callback, bot, state)
        return

    await callback.message.edit_text(
        _account_action_failed_text(),
        reply_markup=AccountKeyboards.back_to_list(s=s),
        parse_mode="HTML",
    )


async def _cancel_action(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _back_to_accounts_list(callback, bot, state)
    await reveal_main_menu(callback.message, callback.from_user.id)
