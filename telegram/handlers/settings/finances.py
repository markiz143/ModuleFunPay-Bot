from datetime import datetime, timedelta, timezone
from html import escape
import asyncio
import logging
import re

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext

from services.account_service import AccountService
from services.settings_service import SettingsService
from services.encryption_service import get_encryption_service
from services.timezone_defaults import (
    local_day_bounds_utc,
    timezone_for_settings,
    to_account_time,
)
from telegram.keyboards.settings_finances_kb import (
    FinancesKeyboards, SBP_BANKS,
)
from telegram.locales import get_strings
from telegram.handlers.settings.ui import (
    settings_error,
    settings_screen,
    settings_text,
    show_settings_loading,
)
from telegram.states import FinancesSG, StateData

logger = logging.getLogger("handlers.settings.finances")

router = Router()


class _SyntheticFinancesCallback:
    def __init__(self, message: Message, message_id: int, data: str) -> None:
        self.from_user = message.from_user
        self.data = data
        self.message = type(
            "_SyntheticFinancesMessage",
            (),
            {"chat": message.chat, "message_id": message_id},
        )()


@router.callback_query(F.data.startswith(f"{FinancesKeyboards.PREFIX_FIN}:"))
async def handle_finances_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    call = callback
    account_id = int(call.data.split(":")[-1])
    user_id = call.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    await bot.edit_message_text(
        settings_screen(s.fin_menu_title),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.finances_menu(
            account_id, settings.auto_withdrawal_enabled,
            settings.balance_notification_enabled,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


@router.callback_query(F.data.startswith(f"{FinancesKeyboards.PREFIX_WD}:"))
async def handle_withdrawal(callback: CallbackQuery, bot: Bot, state: FSMContext):
    call = callback
    parts = call.data.split(":")

    if len(parts) == 2:
        await _show_withdrawal_menu(call, bot)
    elif parts[1] == "toggle":
        await _toggle_withdrawal(call, bot)
    elif parts[1] == "method":
        await _show_method_select(call, bot)
    elif parts[1] == "card":
        await _start_card_input(call, bot, state)
    elif parts[1] == "sbp":
        await _show_sbp_banks(call, bot, int(parts[3]) if len(parts) > 3 else 1)
    elif parts[1] == "sbp_bank":
        await _select_sbp_bank(call, bot, state)
    elif parts[1] == "usdt":
        await _start_usdt_input(call, bot, state)
    elif parts[1] == "min":
        await _show_min_amount(call, bot)
    elif parts[1] == "min_set":
        await _set_min_amount(call, bot)
    elif parts[1] == "min_custom":
        await _start_min_custom(call, bot, state)
    elif parts[1] == "schedule":
        await _show_schedule(call, bot)
    elif parts[1] == "sched_set":
        await _set_schedule(call, bot)
    elif parts[1] == "reserve":
        await _show_reserve(call, bot)
    elif parts[1] == "res_set":
        await _set_reserve(call, bot)
    elif parts[1] == "res_custom":
        await _start_reserve_custom(call, bot, state)
    elif parts[1] == "history_date":
        await _start_withdrawal_history_date(call, bot, state)
    elif parts[1] == "history_date_reset":
        await _reset_withdrawal_history_date(call, bot, state)
    elif parts[1] == "history_page_input":
        await _start_withdrawal_history_page_input(call, bot, state)
    elif parts[1] == "history_clear":
        await _clear_withdrawal_history(call, bot, state)
    elif parts[1] == "history":
        await _show_withdrawal_history(call, bot, state)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{FinancesKeyboards.PREFIX_BN}:"))
async def handle_balance(callback: CallbackQuery, bot: Bot, state: FSMContext):
    call = callback
    parts = call.data.split(":")
    if len(parts) == 2:
        await _show_balance_menu(call, bot)
    elif parts[1] == "toggle":
        await _toggle_balance(call, bot)
    elif parts[1] == "threshold":
        await _show_threshold(call, bot)
    elif parts[1] == "thr_set":
        await _set_threshold(call, bot)
    elif parts[1] == "thr_custom":
        await _start_threshold_custom(call, bot, state)
    await callback.answer()


@router.callback_query(F.data.startswith(f"{FinancesKeyboards.PREFIX_FR}:"))
async def handle_report(callback: CallbackQuery, bot: Bot, state: FSMContext):
    call = callback
    parts = call.data.split(":")
    account_id = int(parts[1])
    period = parts[2] if len(parts) > 2 else "month"

    user_id = call.from_user.id
    s = get_strings(user_id)
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.err_account_not_found, show_alert=True)
        return

    await show_settings_loading(callback)
    funpay_url = f"https://funpay.com/users/{account.funpay_user_id}/" if account.funpay_user_id else None
    username_display = f'<a href="{funpay_url}">{account.username}</a>' if funpay_url else account.username

    period_names = {
        "today": s.fin_report_today,
        "week": s.fin_report_week,
        "month": s.fin_report_month,
        "all": s.fin_report_all,
    }
    period_label = period_names.get(period, s.fin_report_month)

    from database.models import WithdrawalLog
    from database.session import get_session_sync
    from sqlalchemy import func as sa_func

    settings = await SettingsService.get_or_create_settings(account_id)
    account_timezone = timezone_for_settings(settings)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(account_timezone)
    if period == "today":
        local_start = now_local.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    elif period == "week":
        local_start = (
            now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            - timedelta(days=6)
        )
    elif period == "month":
        local_start = (
            now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            - timedelta(days=29)
        )
    else:
        local_start = None
    start = (
        local_start.astimezone(timezone.utc)
        if local_start is not None
        else None
    )

    def _load_report_values() -> dict[str, float | int]:
        with get_session_sync() as session:
            withdrawal_filters = [
                WithdrawalLog.account_id == account_id,
                WithdrawalLog.status == "completed",
            ]
            if start is not None:
                withdrawal_filters.append(
                    WithdrawalLog.created_at >= start
                )

            withdrawals_count = (
                session.query(sa_func.count(WithdrawalLog.id))
                .filter(*withdrawal_filters)
                .scalar()
                or 0
            )
            withdrawals_sum = (
                session.query(sa_func.sum(WithdrawalLog.amount))
                .filter(*withdrawal_filters)
                .scalar()
                or 0
            )
            withdrawals_commission = (
                session.query(sa_func.sum(WithdrawalLog.commission))
                .filter(*withdrawal_filters)
                .scalar()
                or 0
            )
            withdrawals_received = (
                session.query(
                    sa_func.sum(
                        WithdrawalLog.amount
                        - sa_func.coalesce(
                            WithdrawalLog.commission,
                            0,
                        )
                    )
                )
                .filter(*withdrawal_filters)
                .scalar()
                or 0
            )

        return {
            "withdrawals_count": withdrawals_count,
            "withdrawals_sum": withdrawals_sum,
            "withdrawals_commission": withdrawals_commission,
            "withdrawals_received": withdrawals_received,
        }

    report_values = await asyncio.to_thread(_load_report_values)
    withdrawals_count = report_values["withdrawals_count"]
    withdrawals_sum = report_values["withdrawals_sum"]
    withdrawals_commission = report_values["withdrawals_commission"]
    withdrawals_received = report_values["withdrawals_received"]

    balance = "—"
    try:
        from services.encryption_service import get_encryption_service
        from funpay_api.account import Account as FPAccount, parse_proxy
        encryption = get_encryption_service()
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
        fp = FPAccount(golden_key=golden_key, proxy=proxy)
        await asyncio.to_thread(fp.get)
        balance = f"{fp.total_balance} ₽"
    except Exception:
        pass

    text = (
        f"{s.fin_report}\n\n"
        f"📅 Период: <code>{period_label}</code>\n\n"
        f"💸 Автовыводы\n"
        f"└ Успешных: <code>{withdrawals_count}</code>\n\n"
        f"💰 Выводы\n"
        f"├ Выведено: <code>{withdrawals_sum:.0f} ₽</code>\n"
        f"├ Получено: <code>{withdrawals_received:.0f} ₽</code>\n"
        f"└ Комиссия: <code>{withdrawals_commission:.0f} ₽</code>\n\n"
        f"💰 Баланс: <code>{balance}</code>"
    )

    await bot.edit_message_text(
        settings_text(text),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.report_menu(account_id, period, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


@router.message(FinancesSG.waiting_card_number)
@router.message(FinancesSG.waiting_sbp_phone)
@router.message(FinancesSG.waiting_usdt_address)
@router.message(FinancesSG.waiting_min_amount_custom)
@router.message(FinancesSG.waiting_reserve_custom)
@router.message(FinancesSG.waiting_balance_threshold_custom)
@router.message(FinancesSG.waiting_withdrawal_history_date)
@router.message(FinancesSG.waiting_withdrawal_history_page)
async def handle_text_input(message: Message, bot: Bot, state: FSMContext):
    current_state = await state.get_state()
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    if not account_id:
        await state.clear()
        return

    if current_state == FinancesSG.waiting_card_number.state:
        await _process_card_number(message, bot, state, account_id, prompt_msg_id)
    elif current_state == FinancesSG.waiting_sbp_phone.state:
        await _process_sbp_phone(message, bot, state, account_id, data, prompt_msg_id)
    elif current_state == FinancesSG.waiting_usdt_address.state:
        await _process_usdt_address(message, bot, state, account_id, prompt_msg_id)
    elif current_state == FinancesSG.waiting_min_amount_custom.state:
        await _process_min_amount(message, bot, state, account_id, prompt_msg_id)
    elif current_state == FinancesSG.waiting_reserve_custom.state:
        await _process_reserve(message, bot, state, account_id, prompt_msg_id)
    elif current_state == FinancesSG.waiting_balance_threshold_custom.state:
        await _process_threshold(message, bot, state, account_id, prompt_msg_id)
    elif current_state == FinancesSG.waiting_withdrawal_history_date.state:
        await _process_withdrawal_history_date(
            message,
            bot,
            state,
            account_id,
            prompt_msg_id,
        )
    elif current_state == FinancesSG.waiting_withdrawal_history_page.state:
        await _process_withdrawal_history_page_input(
            message,
            bot,
            state,
            account_id,
            prompt_msg_id,
        )


async def _show_withdrawal_menu(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[1])
    user_id = call.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    method = settings.withdrawal_method
    if method:
        encryption = get_encryption_service()
        try:
            if method == "card" and settings.withdrawal_card_encrypted:
                raw = encryption.decrypt(settings.withdrawal_card_encrypted)
                masked = f"•••• •••• •••• {raw[-4:]}"
                method_line = f"💳 Карта: <code>{masked}</code>"
            elif method == "sbp" and settings.withdrawal_sbp_phone_encrypted:
                raw = encryption.decrypt(settings.withdrawal_sbp_phone_encrypted)
                masked = f"+7•••••••{raw[-4:]}"
                bank = settings.withdrawal_sbp_bank or "—"
                method_line = f"📱 СБП: <code>{masked}</code> <code>({bank})</code>"
            elif method == "usdt" and settings.withdrawal_usdt_address_encrypted:
                raw = encryption.decrypt(settings.withdrawal_usdt_address_encrypted)
                masked = f"{raw[:4]}•••••••{raw[-4:]}"
                method_line = f"💎 USDT: <code>{masked}</code>"
            else:
                method_line = "⚠️ Адрес не настроен"
        except Exception:
            method_line = "⚠️ Ошибка чтения адреса"
        method_block = (
            f"💳 Способ вывода: <code>{method.upper()}</code>\n"
            f"{method_line}"
        )
    else:
        method_block = ""

    title = s.fin_auto_withdrawal.format(status="").strip()
    text = f"{title}\n\n{method_block}" if method_block else title
    await bot.edit_message_text(
        settings_text(text),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.withdrawal_menu(
            account_id, settings.auto_withdrawal_enabled,
            settings.withdrawal_method, settings.withdrawal_min_amount,
            settings.withdrawal_reserve,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _toggle_withdrawal(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    settings = await SettingsService.get_or_create_settings(account_id)
    if not settings.auto_withdrawal_enabled:
        method = settings.withdrawal_method
        prerequisite_error = None
        if method == "card" and not settings.withdrawal_card_encrypted:
            prerequisite_error = "Сначала укажите реквизиты банковской карты."
        elif method == "sbp" and (
            not settings.withdrawal_sbp_bank
            or not settings.withdrawal_sbp_phone_encrypted
        ):
            prerequisite_error = "Сначала полностью настройте реквизиты СБП."
        elif method == "usdt" and not settings.withdrawal_usdt_address_encrypted:
            prerequisite_error = "Сначала укажите адрес USDT."
        elif method not in {"card", "sbp", "usdt"}:
            prerequisite_error = "Сначала выберите и настройте способ вывода."

        if prerequisite_error:
            await call.answer(prerequisite_error, show_alert=True)
            return

    await SettingsService.toggle_setting(account_id, "auto_withdrawal_enabled")
    call = call.model_copy(update={'data': f"{FinancesKeyboards.PREFIX_WD}:{account_id}"})
    await _show_withdrawal_menu(call, bot)


async def _show_method_select(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await bot.edit_message_text(
        s.fin_withdrawal_settings_btn,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.withdrawal_method_select(account_id, s=s),
    )


async def _start_card_input(call: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await state.set_state(FinancesSG.waiting_card_number)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(f"{s.fin_method_card}\n\n"
        "Введите номер карты для вывода.\n\n"
        "Формат: <code>0000 0000 0000 0000</code>\n\n"
        "⬇️ Отправьте номер карты:"),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.card_input_cancel(account_id, s=s),
    )


async def _show_sbp_banks(call: CallbackQuery, bot: Bot, page: int = 1):
    parts = call.data.split(":")
    account_id = int(parts[2])
    user_id = call.from_user.id
    s = get_strings(user_id)

    await bot.edit_message_text(
        settings_text(f"{s.fin_method_sbp}\n\n"
        "Выберите банк:"),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.sbp_banks(account_id, page, s=s),
    )


async def _select_sbp_bank(call: CallbackQuery, bot: Bot, state: FSMContext):
    parts = call.data.split(":")
    account_id = int(parts[2])
    bank = SBP_BANKS[int(parts[3])]
    user_id = call.from_user.id
    s = get_strings(user_id)

    await state.set_state(FinancesSG.waiting_sbp_phone)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_SBP_BANK: bank,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })

    await bot.edit_message_text(
        settings_text(f"📱 <code>СБП</code> — Номер телефона\n\n"
        f"Банк: <code>{bank}</code>\n\n"
        f"Введите номер телефона для вывода.\n\n"
        f"Формат: <code>+7XXXXXXXXXX</code>\n\n"
        f"⬇️ Отправьте номер:"),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.sbp_phone_cancel(account_id, s=s),
    )


async def _start_usdt_input(call: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await state.set_state(FinancesSG.waiting_usdt_address)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(f"{s.fin_method_usdt}\n\n"
        "Введите адрес кошелька <code>TRC20</code>\n"
        "для вывода.\n\n"
        "⬇️ Отправьте адрес:"),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.usdt_input_cancel(account_id, s=s),
    )


async def _show_min_amount(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        s.fin_min_amount_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.min_amount_picker(
            account_id,
            settings.withdrawal_min_amount,
            s=s,
        ),
    )


async def _set_min_amount(call: CallbackQuery, bot: Bot):
    parts = call.data.split(":")
    account_id = int(parts[2])
    value = int(parts[3])
    await SettingsService.update_setting(account_id, "withdrawal_min_amount", value)
    call = call.model_copy(
        update={"data": f"{FinancesKeyboards.PREFIX_WD}:min:{account_id}"}
    )
    await _show_min_amount(call, bot)


async def _start_min_custom(call: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await state.set_state(FinancesSG.waiting_min_amount_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        s.fin_min_amount_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.min_amount_input_cancel(account_id, s=s),
    )


async def _show_schedule(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        s.fin_schedule_btn,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.schedule_picker(account_id, settings.withdrawal_schedule, s=s),
    )


async def _set_schedule(call: CallbackQuery, bot: Bot):
    parts = call.data.split(":")
    account_id = int(parts[2])
    schedule = parts[3]
    await SettingsService.update_setting(account_id, "withdrawal_schedule", schedule)
    call = call.model_copy(
        update={"data": f"{FinancesKeyboards.PREFIX_WD}:schedule:{account_id}"}
    )
    await _show_schedule(call, bot)


async def _show_reserve(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        s.fin_reserve_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.reserve_picker(
            account_id,
            settings.withdrawal_reserve,
            s=s,
        ),
    )


async def _set_reserve(call: CallbackQuery, bot: Bot):
    parts = call.data.split(":")
    account_id = int(parts[2])
    value = int(parts[3])
    await SettingsService.update_setting(account_id, "withdrawal_reserve", value)
    call = call.model_copy(
        update={"data": f"{FinancesKeyboards.PREFIX_WD}:reserve:{account_id}"}
    )
    await _show_reserve(call, bot)


async def _start_reserve_custom(call: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await state.set_state(FinancesSG.waiting_reserve_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        s.fin_reserve_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.reserve_input_cancel(account_id, s=s),
    )


async def _clear_withdrawal_history(
    call: CallbackQuery,
    bot: Bot,
    state: FSMContext | None = None,
) -> None:
    account_id = int(call.data.split(":")[2])
    account = await AccountService.get_account_by_id(account_id, call.from_user.id)
    if account is None:
        return
    from database.models import WithdrawalLog
    from database.session import get_session_sync

    with get_session_sync() as session:
        session.query(WithdrawalLog).filter_by(account_id=account_id).delete(
            synchronize_session=False
        )
        session.commit()
    call = call.model_copy(
        update={"data": f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}:1"}
    )
    await _show_withdrawal_history(call, bot, state)


async def _get_withdrawal_history_date_filter(
    state: FSMContext | None,
    account_id: int,
) -> datetime | None:
    if state is None:
        return None
    data = await state.get_data()
    if data.get("withdrawal_history_filter_account_id") != account_id:
        return None
    raw_date = data.get("withdrawal_history_filter_date")
    if not raw_date:
        return None
    try:
        return datetime.strptime(str(raw_date), "%Y-%m-%d")
    except ValueError:
        return None


async def _show_withdrawal_history(
    call: CallbackQuery,
    bot: Bot,
    state: FSMContext | None = None,
):
    parts = call.data.split(":")
    account_id = int(parts[2])
    requested_page = int(parts[3]) if len(parts) > 3 else 1
    user_id = call.from_user.id
    s = get_strings(user_id)
    if state is not None:
        await state.set_state(None)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    account_tz = timezone_for_settings(settings)
    date_filter = await _get_withdrawal_history_date_filter(state, account_id)
    if date_filter is not None:
        date_from, date_to = local_day_bounds_utc(date_filter, account_tz)
    else:
        date_from = None
        date_to = None

    total_count = min(
        50,
        await SettingsService.count_withdrawal_logs(
            account_id,
            date_from=date_from,
            date_to=date_to,
        ),
    )
    total_pages = max(1, (total_count + 9) // 10)
    page = min(max(1, requested_page), total_pages)
    logs = await SettingsService.get_withdrawal_logs(
        account_id,
        limit=10,
        offset=(page - 1) * 10,
        date_from=date_from,
        date_to=date_to,
    )

    def _money(value: float | None) -> str:
        amount = float(value or 0)
        if amount.is_integer():
            return f"{amount:,.0f}".replace(",", " ")
        return f"{amount:,.2f}".replace(",", " ")

    method_names = {
        "card": ("💳", "Банковская карта"),
        "sbp": ("📱", "СБП"),
        "usdt": ("💎", "USDT TRC20"),
    }
    status_names = {
        "completed": "✅ Вывод выполнен",
        "pending": "⏳ Вывод в обработке",
        "failed": "❌ Вывод не выполнен",
    }

    lines = ["📜 <b>История</b>"]
    previous_date = object()
    today = datetime.now(account_tz).date()
    for log in logs:
        created_at = log.created_at
        if created_at is not None:
            created_at = to_account_time(created_at, account_tz)
        log_date = created_at.date() if created_at else None
        if log_date != previous_date:
            if log_date == today:
                date_label = "Сегодня"
            elif log_date == today - timedelta(days=1):
                date_label = "Вчера"
            elif created_at:
                date_label = created_at.strftime("%d.%m.%Y")
            else:
                date_label = "Без даты"
            lines.append(f"\n📅 <b>{date_label}</b>")
            previous_date = log_date

        time_text = created_at.strftime("%H:%M") if created_at else "--:--"
        status_text = status_names.get(
            log.status,
            f"ℹ️ {escape(log.status or 'Статус неизвестен')}",
        )
        method_icon, method_name = method_names.get(
            log.method,
            ("💳", escape(log.method or "Не указан")),
        )
        amount = float(log.amount or 0)
        commission = float(log.commission or 0)
        block = [
            f"<code>{time_text}</code>  {status_text}",
            f"· {method_icon} Способ: <code>{method_name}</code>",
            f"· 💰 Сумма: <code>{_money(amount)} ₽</code>",
        ]
        if log.status == "completed":
            block.extend([
                f"· 💸 Комиссия: <code>{_money(commission)} ₽</code>",
                f"· 📥 Получено: <code>{_money(amount - commission)} ₽</code>",
            ])
        if log.withdrawal_id:
            block.append(
                f"· 🧾 ID операции: <code>{escape(log.withdrawal_id)}</code>"
            )
        if log.error_message:
            block.append(
                "· Причина: <code>Не удалось подтвердить результат "
                "вывода.</code>"
            )
        lines.append("\n".join(block))

    text = "\n\n".join(lines)

    await bot.edit_message_text(
        settings_text(text),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.withdrawal_history(
            account_id,
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter is not None
                else None
            ),
            page=page,
            total_pages=total_pages,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _start_withdrawal_history_page_input(
    call: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = call.data.split(":")
    account_id = int(parts[2])
    total_pages = max(1, min(5, int(parts[3])))
    current_page = min(total_pages, max(1, int(parts[4])))
    await state.set_state(FinancesSG.waiting_withdrawal_history_page)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
        "withdrawal_history_total_pages": total_pages,
        "withdrawal_history_current_page": current_page,
    })
    await bot.edit_message_text(
        settings_text(
            "📜 <b>История</b>\n\n"
            f"Доступно страниц: <code>{total_pages}</code>\n\n"
            "Введите номер страницы:"
        ),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.withdrawal_history_page_input_cancel(
            account_id,
            current_page,
            s=get_strings(call.from_user.id),
        ),
    )


async def _process_withdrawal_history_page_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
    account_id: int,
    prompt_message_id: int | None,
) -> None:
    data = await state.get_data()
    total_pages = max(
        1,
        min(5, int(data.get("withdrawal_history_total_pages", 1))),
    )
    current_page = min(
        total_pages,
        max(1, int(data.get("withdrawal_history_current_page", 1))),
    )
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if prompt_message_id is None:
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
            reply_markup=(
                FinancesKeyboards.withdrawal_history_page_input_cancel(
                    account_id,
                    current_page,
                    s=get_strings(message.from_user.id),
                )
            ),
        )
        return

    await state.set_state(None)
    call = _SyntheticFinancesCallback(
        message,
        prompt_message_id,
        f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}:{page}",
    )
    await _show_withdrawal_history(call, bot, state)


async def _start_withdrawal_history_date(
    call: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    account_id = int(call.data.split(":")[2])
    s = get_strings(call.from_user.id)
    await state.set_state(FinancesSG.waiting_withdrawal_history_date)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        settings_text(
            "📜 <b>История</b>\n\n"
            "Введите дату в формате <code>ДД.ММ.ГГГГ</code>:"
        ),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.withdrawal_history_date_input_cancel(
            account_id,
            s=s,
        ),
    )


async def _process_withdrawal_history_date(
    message: Message,
    bot: Bot,
    state: FSMContext,
    account_id: int,
    prompt_message_id: int | None,
) -> None:
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if prompt_message_id is None:
        await state.clear()
        return

    try:
        selected_date = datetime.strptime(
            (message.text or "").strip(),
            "%d.%m.%Y",
        )
    except ValueError:
        await bot.edit_message_text(
            settings_text(
                "❌ <b>Неверный формат даты</b>\n\n"
                "Введите дату в формате <code>ДД.ММ.ГГГГ</code>."
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=FinancesKeyboards.withdrawal_history_date_input_cancel(
                account_id,
                s=get_strings(message.from_user.id),
            ),
        )
        return

    await state.update_data(
        withdrawal_history_filter_account_id=account_id,
        withdrawal_history_filter_date=selected_date.strftime("%Y-%m-%d"),
    )
    await state.set_state(None)
    call = _SyntheticFinancesCallback(
        message,
        prompt_message_id,
        f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}",
    )
    await _show_withdrawal_history(call, bot, state)


async def _reset_withdrawal_history_date(
    call: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    account_id = int(call.data.split(":")[2])
    await state.update_data(
        withdrawal_history_filter_account_id=account_id,
        withdrawal_history_filter_date=None,
    )
    call = call.model_copy(
        update={
            "data": f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}"
        }
    )
    await _show_withdrawal_history(call, bot, state)


async def _show_balance_menu(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[1])
    user_id = call.from_user.id
    s = get_strings(user_id)

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    settings = await SettingsService.get_or_create_settings(account_id)

    await bot.edit_message_text(
        s.fin_balance_notification.format(status="").strip(),
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.balance_menu(
            account_id, settings.balance_notification_enabled,
            settings.balance_threshold,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _toggle_balance(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    await SettingsService.toggle_setting(account_id, "balance_notification_enabled")
    call = call.model_copy(update={'data': f"{FinancesKeyboards.PREFIX_BN}:{account_id}"})
    await _show_balance_menu(call, bot)


async def _show_threshold(call: CallbackQuery, bot: Bot):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    settings = await SettingsService.get_or_create_settings(account_id)
    await bot.edit_message_text(
        s.fin_balance_threshold_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.balance_threshold_picker(
            account_id,
            settings.balance_threshold,
            s=s,
        ),
    )


async def _set_threshold(call: CallbackQuery, bot: Bot):
    parts = call.data.split(":")
    account_id = int(parts[2])
    value = int(parts[3])
    await SettingsService.update_setting(account_id, "balance_threshold", value)
    call = call.model_copy(
        update={"data": f"{FinancesKeyboards.PREFIX_BN}:threshold:{account_id}"}
    )
    await _show_threshold(call, bot)


async def _start_threshold_custom(call: CallbackQuery, bot: Bot, state: FSMContext):
    account_id = int(call.data.split(":")[2])
    user_id = call.from_user.id
    s = get_strings(user_id)
    await state.set_state(FinancesSG.waiting_balance_threshold_custom)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: call.message.message_id,
    })
    await bot.edit_message_text(
        s.fin_balance_threshold_title,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=FinancesKeyboards.balance_threshold_cancel(account_id, s=s),
    )


async def _process_card_number(message: Message, bot: Bot, state: FSMContext, account_id: int, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)
    raw = message.text.strip().replace(" ", "").replace("-", "")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not re.match(r"^\d{16}$", raw):
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input,
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=FinancesKeyboards.card_input_cancel(account_id, s=s),
            )
        else:
            await message.answer(
                s.err_invalid_input,
                reply_markup=FinancesKeyboards.card_input_cancel(account_id, s=s),
            )
        return

    encryption = get_encryption_service()
    encrypted = encryption.encrypt(raw)

    await SettingsService.update_setting(account_id, "withdrawal_method", "card")
    await SettingsService.update_setting(account_id, "withdrawal_card_encrypted", encrypted)

    masked = f"•••• •••• •••• {raw[-4:]}"
    await state.clear()
    text = (
        f"{s.msg_saved}\n\n"
        f"{s.fin_method_card}: <code>{masked}</code>\n"
        f"💰 Комиссия: <code>3%</code>"
    )
    kb = FinancesKeyboards.method_saved(account_id, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


async def _process_sbp_phone(message: Message, bot: Bot, state: FSMContext, account_id: int, data: dict, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)
    raw = message.text.strip().replace(" ", "").replace("-", "")

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not re.match(r"^\+7\d{10}$", raw):
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input,
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=FinancesKeyboards.sbp_phone_cancel(account_id, s=s),
            )
        else:
            await message.answer(
                s.err_invalid_input,
                reply_markup=FinancesKeyboards.sbp_phone_cancel(account_id, s=s),
            )
        return

    bank = data.get(StateData.SETTINGS_SBP_BANK, "—")
    encryption = get_encryption_service()
    encrypted = encryption.encrypt(raw)

    await SettingsService.update_setting(account_id, "withdrawal_method", "sbp")
    await SettingsService.update_setting(account_id, "withdrawal_sbp_bank", bank)
    await SettingsService.update_setting(account_id, "withdrawal_sbp_phone_encrypted", encrypted)

    masked = f"+7•••••••{raw[-4:]}"
    await state.clear()
    text = (
        f"{s.msg_saved}\n\n"
        f"{s.fin_method_sbp}: <code>{masked}</code>\n"
        f"{s.fin_bank_btn.format(bank=bank)}\n"
        f"💰 Комиссия: <code>3%</code>"
    )
    kb = FinancesKeyboards.method_saved(account_id, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


async def _process_usdt_address(message: Message, bot: Bot, state: FSMContext, account_id: int, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)
    raw = message.text.strip()

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not re.match(r"^T[a-zA-Z0-9]{33}$", raw):
        if prompt_msg_id:
            await bot.edit_message_text(
                s.err_invalid_input,
                chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=FinancesKeyboards.usdt_input_cancel(account_id, s=s),
            )
        else:
            await message.answer(
                s.err_invalid_input,
                reply_markup=FinancesKeyboards.usdt_input_cancel(account_id, s=s),
            )
        return

    encryption = get_encryption_service()
    encrypted = encryption.encrypt(raw)

    await SettingsService.update_setting(account_id, "withdrawal_method", "usdt")
    await SettingsService.update_setting(account_id, "withdrawal_usdt_address_encrypted", encrypted)

    masked = f"{raw[:1]}•••••••{raw[-4:]}"
    await state.clear()
    text = (
        f"{s.msg_saved}\n\n"
        f"{s.fin_method_usdt}: <code>{masked}</code>\n"
        f"💰 Комиссия: <code>6%</code>"
    )
    kb = FinancesKeyboards.method_saved(account_id, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


async def _process_min_amount(message: Message, bot: Bot, state: FSMContext, account_id: int, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        value = int(message.text.strip().replace(" ", ""))
    except ValueError:
        err_text = "❌ Введите число."
        err_kb = FinancesKeyboards.min_amount_input_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    if value < 50 or value > 100000:
        err_text = "❌ Сумма должна быть от 50 до 100 000 ₽."
        err_kb = FinancesKeyboards.min_amount_input_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    await SettingsService.update_setting(account_id, "withdrawal_min_amount", value)
    await state.clear()
    text = s.fin_min_amount_title
    kb = FinancesKeyboards.min_amount_picker(account_id, value, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=kb,
        )
    else:
        await message.answer(text, reply_markup=kb)


async def _process_reserve(message: Message, bot: Bot, state: FSMContext, account_id: int, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        value = int(message.text.strip().replace(" ", ""))
    except ValueError:
        err_text = "❌ Введите число."
        err_kb = FinancesKeyboards.reserve_input_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    if value < 0 or value > 100000:
        err_text = "❌ Сумма должна быть от 0 до 100 000 ₽."
        err_kb = FinancesKeyboards.reserve_input_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    await SettingsService.update_setting(account_id, "withdrawal_reserve", value)
    await state.clear()
    text = s.fin_reserve_title
    kb = FinancesKeyboards.reserve_picker(account_id, value, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=kb,
        )
    else:
        await message.answer(text, reply_markup=kb)


async def _process_threshold(message: Message, bot: Bot, state: FSMContext, account_id: int, prompt_msg_id: int = None):
    user_id = message.from_user.id
    s = get_strings(user_id)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    try:
        value = int(message.text.strip().replace(" ", ""))
    except ValueError:
        err_text = "❌ Введите число."
        err_kb = FinancesKeyboards.balance_threshold_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    if value < 100 or value > 1000000:
        err_text = "❌ Сумма должна быть от 100 до 1 000 000 ₽."
        err_kb = FinancesKeyboards.balance_threshold_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await message.answer(err_text, reply_markup=err_kb)
        return

    await SettingsService.update_setting(account_id, "balance_threshold", value)
    await state.clear()
    text = s.fin_balance_threshold_title
    kb = FinancesKeyboards.balance_threshold_picker(
        account_id,
        value,
        s=s,
    )
    if prompt_msg_id:
        await bot.edit_message_text(
            text,
            chat_id=message.chat.id,
            message_id=prompt_msg_id,
            reply_markup=kb,
        )
    else:
        await message.answer(text, reply_markup=kb)
