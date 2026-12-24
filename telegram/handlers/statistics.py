from services.selected_account import narrow_to_selected
import asyncio
import html
import logging
import re
import time
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message

from database.models import AccountStatus
from services.statistics_service import StatisticsService
from telegram.keyboards.main_menu import MainMenu
from telegram.keyboards.statistics_keyboards import StatisticsKeyboards
from telegram.locales import all_texts, get_strings
from telegram.states import StatisticsSG
from telegram.utils import LOADING_EMOJI, account_unavailable_text

logger = logging.getLogger("handlers.statistics")

router = Router()

_cooldowns: dict[tuple[int, int], float] = {}
_stats_cache: dict[tuple[int, int], dict] = {}
_lots_cache: dict[tuple[int, int], list] = {}
_lot_sort: dict[tuple[int, int], str] = {}
_orders_cache: dict[tuple[int, int, str], dict] = {}
_order_cache_updated_at: dict[tuple[int, int, str], float] = {}
_order_cache_providers: dict[tuple[int, int, str], object] = {}
_operation_lists_cache: dict[tuple[int, int, str], list[dict]] = {}
_cache_updated_at: dict[tuple, float] = {}
_cache_providers: dict[tuple, object] = {}

COOLDOWN_SECONDS = 30
PAGE_SIZE = 10
MAX_HISTORY_ITEMS = 100
CACHE_TTL_SECONDS = 30
_LOADING_EMOJI = LOADING_EMOJI


def _separator(title: str) -> str:
    return "━" * max(5, round(len(title) * 0.75) + 2)


def _fmt_price(price: float, currency: str = "₽") -> str:
    if price == int(price):
        return f"{int(price):,} {currency}".replace(",", " ")
    return f"{price:,.2f} {currency}".replace(",", " ")


def _mono(text: str) -> str:
    return f"<code>{html.escape(str(text))}</code>"


def _safe(value) -> str:
    return html.escape(str(value or "—"))


def _profile_link(username, funpay_user_id) -> str:
    safe_name = _safe(username or "Аккаунт")
    if not funpay_user_id:
        return safe_name
    safe_id = html.escape(str(funpay_user_id), quote=True)
    return f'<a href="https://funpay.com/users/{safe_id}/">{safe_name}</a>'


def _absolute_funpay_url(value) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        return f"https://funpay.com{url}"
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return f"https://funpay.com/{url.lstrip('/')}"


def _linked_text(label, url) -> str:
    safe_label = _safe(label)
    safe_url = html.escape(_absolute_funpay_url(url), quote=True)
    return f'<a href="{safe_url}">{safe_label}</a>' if safe_url else safe_label


def _split_date_time(date_value, time_value=None) -> tuple[str, str]:
    date_text = str(date_value or "").strip()
    time_text = str(time_value or "").strip()
    if time_text:
        return date_text or "—", time_text
    match = re.search(r"(?:,\s*|\s+)(\d{1,2}:\d{2}(?::\d{2})?)$", date_text)
    if match:
        return date_text[:match.start()].rstrip(" ,") or "—", match.group(1)
    return date_text or "—", "—"


def _callback_page(callback: CallbackQuery) -> tuple[int, bool]:
    parts = callback.data.split(":")
    if len(parts) > 2:
        try:
            return max(1, int(parts[-1])), True
        except ValueError:
            pass
    return 1, False


def _cache_is_fresh(key: tuple, provider: object) -> bool:
    updated_at = _cache_updated_at.get(key)
    return (
        updated_at is not None
        and _cache_providers.get(key) is provider
        and (time.monotonic() - updated_at) < CACHE_TTL_SECONDS
    )


def _stat_line(label: str, count, price_sum, currency: str) -> str:
    try:
        number = int(count)
    except (TypeError, ValueError):
        number = 0
    return f"{label}: {_mono(f'{number} ({_fmt_price(price_sum, currency)})')}"


async def _run_statistics_call(func, *args):
    return await asyncio.to_thread(func, *args)


async def _has_multiple_accounts(user_id: int) -> bool:
    accounts = await StatisticsService.get_user_accounts(user_id)
    accounts = narrow_to_selected(user_id, accounts)
    return len(accounts) > 1


async def _account_context_line(user_id: int, username, funpay_user_id) -> str:
    if not await _has_multiple_accounts(user_id):
        return ""
    return f"👤 Аккаунт: {_profile_link(username, funpay_user_id)}\n"


def _account_stats_text(account, stats: dict) -> str:
    fp_id = stats.get("user_id", "")
    account_link = _profile_link(stats.get("username", account.username), fp_id)
    balance = stats.get("balance", 0)
    currency = stats.get("currency", "₽")
    rating = stats.get("rating")
    rating_text = rating if rating is not None else "—"
    active_count = stats.get("active_orders_count", 0)
    active_orders = stats.get("active_orders", [])
    pending_sum = sum(float(order.get("price", 0) or 0) for order in active_orders)
    available = stats.get("available_funds", {})
    sales = stats.get("sales_stats", {})
    refunds = stats.get("refund_stats", {})
    updated = stats.get("updated_at")
    updated_text = updated.strftime("%H:%M:%S") if updated else "—"

    funds_lines = [
        f"💰 Баланс: {_mono(_fmt_price(balance, currency))}",
        f"📦 В заказах: {_mono(_fmt_price(pending_sum, currency))}",
    ]
    if available:
        funds_lines.extend([
            f"⏱ Через час: {_mono(_fmt_price(available.get('hour', 0), currency))}",
            f"📅 Через день: {_mono(_fmt_price(available.get('day', 0), currency))}",
            f"📅 Через 2 дня: {_mono(_fmt_price(available.get('2day', 0), currency))}",
        ])
    funds_text = "\n".join(funds_lines)
    return (
        "📊 <b>Статистика</b>\n"
        f"{_separator('Статистика')}\n"
        f"👤 Аккаунт: {account_link}\n"
        f"🆔 FunPay ID: {_mono(fp_id or '—')}\n"
        f"⭐ Рейтинг: {_mono(rating_text)}\n"
        f"💬 Отзывов: {_mono(stats.get('reviews_count', 0))}\n"
        f"📦 Активных заказов: {_mono(active_count)}\n\n"
        "💰 <b>Финансы</b>\n"
        f"{_separator('Финансы')}\n"
        f"{funds_text}\n\n"
        "✅ <b>Продажи</b>\n"
        f"{_separator('Продажи')}\n"
        f"{_stat_line('Сегодня', sales.get('day', 0), sales.get('day_sum', 0), currency)}\n"
        f"{_stat_line('За неделю', sales.get('week', 0), sales.get('week_sum', 0), currency)}\n"
        f"{_stat_line('За месяц', sales.get('month', 0), sales.get('month_sum', 0), currency)}\n"
        f"{_stat_line('За всё время', sales.get('all', 0), sales.get('all_sum', 0), currency)}\n\n"
        "↩️ <b>Возвраты</b>\n"
        f"{_separator('Возвраты')}\n"
        f"{_stat_line('Сегодня', refunds.get('day', 0), refunds.get('day_sum', 0), currency)}\n"
        f"{_stat_line('За неделю', refunds.get('week', 0), refunds.get('week_sum', 0), currency)}\n"
        f"{_stat_line('За месяц', refunds.get('month', 0), refunds.get('month_sum', 0), currency)}\n"
        f"{_stat_line('За всё время', refunds.get('all', 0), refunds.get('all_sum', 0), currency)}\n\n"
        f"{_separator('Обновлено')}\n"
        f"🕐 Обновлено: {_mono(updated_text)}"
    )


def _check_cooldown(user_id: int, account_id: int) -> int:
    key = (user_id, account_id)
    last = _cooldowns.get(key, 0)
    elapsed = time.time() - last
    if elapsed < COOLDOWN_SECONDS:
        return int(COOLDOWN_SECONDS - elapsed)
    return 0


def _set_cooldown(user_id: int, account_id: int):
    _cooldowns[(user_id, account_id)] = time.time()


@router.message(F.text.func(lambda t: t in all_texts('mm_statistics')))
async def handle_statistics(message: Message, bot: Bot):
    await _show_stats_entry(message, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.ACCOUNT}:"))
async def handle_select_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_account_stats(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.REFRESH}:"))
async def handle_refresh(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _refresh_stats(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.RETRY}:"))
async def handle_retry(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_account_stats(callback, bot, force_refresh=True)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.ACTIVE_ORDERS}:"))
async def handle_active_orders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_active_orders(callback, bot)


@router.callback_query(F.data.startswith("ntf_active_orders"))
async def handle_notification_active_orders(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = (callback.data or "").split(":")
    account_id = parts[1] if len(parts) > 1 and parts[1].isdigit() else None
    if account_id is None:
        await callback.answer("Откройте «📊 Статистика» → аккаунт → «📦 Активные заказы».", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    if callback.message is None:
        return
    placeholder = await bot.send_message(
        callback.message.chat.id, "📦 <b>Активные заказы</b>\n⏳ Загружаем активные заказы…",
    )
    proxy = callback.model_copy(update={
        "id": "fake",
        "data": f"{StatisticsKeyboards.ACTIVE_ORDERS}:{account_id}",
        "message": placeholder,
    })
    await _show_active_orders(proxy, bot)


@router.callback_query(F.data == StatisticsKeyboards.NOOP)
async def handle_statistics_noop(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.RECENT_SALES}:"))
async def handle_recent_sales(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_recent_sales(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.RECENT_REFUNDS}:"))
async def handle_recent_refunds(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_recent_refunds(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.ORDER_DETAIL}:"))
async def handle_order_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_order_detail(callback, bot, back_to="orders")


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.SALE_DETAIL}:"))
async def handle_sale_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_order_detail(callback, bot, back_to="sales")


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.REFUND_DETAIL}:"))
async def handle_refund_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_order_detail(callback, bot, back_to="refunds")


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.LOT_STATS}:"))
async def handle_lot_stats(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await _show_lot_stats(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.LOT_SORT}:"))
async def handle_lot_sort(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _sort_lots(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.LOT_DETAIL}:"))
async def handle_lot_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_lot_detail(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.BACK_LOTS}:"))
async def handle_back_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_lot_stats(callback, bot, from_cache=True)


@router.callback_query(F.data == StatisticsKeyboards.COMBINED)
async def handle_combined(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_combined_stats(callback, bot)


@router.callback_query(F.data == StatisticsKeyboards.COMBINED_REFRESH)
async def handle_combined_refresh(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_combined_stats(callback, bot, force_refresh=True)


@router.callback_query(F.data == StatisticsKeyboards.MAIN_MENU)
async def handle_main_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    await bot.delete_message(callback.message.chat.id, callback.message.message_id)
    await bot.send_message(
        callback.message.chat.id,
        s.base_main_menu,
        reply_markup=MainMenu.get_keyboard(callback.from_user.id),
    )


@router.callback_query(F.data == StatisticsKeyboards.BACK_LIST)
async def handle_back_list(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_stats_entry_from_callback(callback, bot)


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.BACK_ACCOUNT}:"))
async def handle_back_account(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_account_stats(callback, bot, from_cache=True)


@router.callback_query(F.data == StatisticsKeyboards.GO_ACCOUNTS)
async def handle_go_accounts(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await callback.answer()
    s = get_strings(callback.from_user.id)
    await bot.send_message(
        callback.message.chat.id,
        s.btn_my_accounts,
    )


@router.callback_query(F.data.startswith(f"{StatisticsKeyboards.LIST_PAGE_INPUT}:"))
async def handle_orders_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_orders_page_input(callback, bot, state)


@router.message(StateFilter(StatisticsSG.waiting_orders_page))
async def handle_orders_page_text(message: Message, bot: Bot, state: FSMContext):
    await _process_orders_page_input(message, bot, state)


async def _show_stats_entry(message: Message, bot: Bot):
    s = get_strings(message.from_user.id)
    accounts = await StatisticsService.get_user_accounts(message.from_user.id)

    if not accounts:
        await message.answer(
            s.acc_required_statistics,
            reply_markup=StatisticsKeyboards.no_accounts(s=s),
        )
        return

    accounts = narrow_to_selected(message.from_user.id, accounts)
    if len(accounts) == 1:
        account = accounts[0]
        if account.status != AccountStatus.ACTIVE:
            await message.answer(
                account_unavailable_text(),
                reply_markup=StatisticsKeyboards.account_error(account.id, s=s),
            )
            return
        await _load_and_show_stats(
            message.chat.id,
            message.from_user.id,
            account,
            bot,
            single_account=True,
        )
        return

    await message.answer(
        "📊 <b>Статистика</b>\n"
        f"{_separator('Статистика')}\n"
        "Выберите аккаунт для просмотра статистики.",
        reply_markup=StatisticsKeyboards.account_select(accounts, s=s),
    )


async def _show_stats_entry_from_callback(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    accounts = await StatisticsService.get_user_accounts(callback.from_user.id)

    if not accounts:
        await callback.message.edit_text(
            s.acc_required_statistics,
            reply_markup=StatisticsKeyboards.no_accounts(s=s),
        )
        return

    accounts = narrow_to_selected(callback.from_user.id, accounts)
    if len(accounts) == 1:
        await bot.delete_message(
            callback.message.chat.id,
            callback.message.message_id,
        )
        await bot.send_message(
            callback.message.chat.id,
            s.base_main_menu,
            reply_markup=MainMenu.get_keyboard(callback.from_user.id),
        )
        return

    await callback.message.edit_text(
        "📊 <b>Статистика</b>\n"
        f"{_separator('Статистика')}\n"
        "Выберите аккаунт для просмотра статистики.",
        reply_markup=StatisticsKeyboards.account_select(accounts, s=s),
    )


async def _get_account_by_callback(callback: CallbackQuery) -> Optional[object]:
    parts = callback.data.split(":")
    if len(parts) < 2:
        return None
    try:
        account_id = int(parts[1])
    except ValueError:
        return None
    from services.account_service import AccountService
    return await AccountService.get_account_by_id(account_id, callback.from_user.id)


async def _show_account_stats(callback: CallbackQuery, bot: Bot, from_cache: bool = False, force_refresh: bool = False):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    account = await _get_account_by_callback(callback)
    if not account:
        await bot.edit_message_text(
            s.err_account_not_found,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        )
        return

    cache_key = (callback.from_user.id, account.id)

    if not force_refresh and (
        from_cache
        or _cache_is_fresh(cache_key, StatisticsService.get_account_stats)
    ):
        stats = _stats_cache.get(cache_key)
        if stats is not None:
            await _render_stats(
                callback.message.chat.id,
                callback.message.message_id,
                callback.from_user.id,
                account,
                stats,
                bot,
            )
        else:
            await bot.edit_message_text(
                "📊 <b>Статистика</b>\n"
                f"{_separator('Статистика')}\n"
                "Данные не загружены. Нажмите «Обновить».",
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                reply_markup=StatisticsKeyboards.account_stats(account.id, s=s),
            )
        return

    await _load_and_show_stats(
        callback.message.chat.id, callback.from_user.id, account, bot,
        message_id=callback.message.message_id,
    )


async def _load_and_show_stats(
    chat_id: int,
    user_id: int,
    account,
    bot: Bot,
    message_id: int = None,
    *,
    single_account: bool = False,
):
    s = get_strings(user_id)
    loading_text = _LOADING_EMOJI
    if message_id:
        try:
            await bot.edit_message_text(loading_text, chat_id=chat_id, message_id=message_id)
        except Exception:
            message_id = None

    if not message_id:
        msg = await bot.send_message(chat_id, loading_text)
        message_id = msg.message_id

    stats = await _run_statistics_call(StatisticsService.get_account_stats, account)
    cache_key = (user_id, account.id)
    _stats_cache[cache_key] = stats
    _cache_updated_at[cache_key] = time.monotonic()
    _cache_providers[cache_key] = StatisticsService.get_account_stats

    if not stats.get("success"):
        if single_account:
            text = account_unavailable_text()
        else:
            text = (
                "📊 <b>Статистика</b>\n"
                f"{_separator('Статистика')}\n"
                "❌ Не удалось получить данные аккаунта.\n\n"
                "Проверьте подключение и попробуйте снова."
            )
        await bot.edit_message_text(
            text, chat_id=chat_id, message_id=message_id,
            reply_markup=StatisticsKeyboards.account_error(account.id, s=s),
        )
        return

    await _render_stats(chat_id, message_id, user_id, account, stats, bot)


async def _render_stats(
    chat_id: int,
    message_id: int,
    user_id: int,
    account,
    stats: dict,
    bot: Bot,
):
    await bot.edit_message_text(
        _account_stats_text(
            account,
            stats,
        ),
        chat_id=chat_id,
        message_id=message_id,
        reply_markup=StatisticsKeyboards.account_stats(
            account.id,
            stats.get("active_orders_count", 0),
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _refresh_stats(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    account = await _get_account_by_callback(callback)
    if not account:
        await callback.answer(s.err_account_not_found)
        return

    remaining = _check_cooldown(callback.from_user.id, account.id)
    if remaining > 0:
        await callback.answer(
            f"⏳ Подождите {remaining} сек. перед следующим обновлением.",
            show_alert=True,
        )
        return

    await callback.answer()
    await bot.edit_message_text(
        _LOADING_EMOJI,
        chat_id=callback.message.chat.id, message_id=callback.message.message_id,
    )

    stats = await _run_statistics_call(StatisticsService.get_account_stats, account)
    cache_key = (callback.from_user.id, account.id)
    _stats_cache[cache_key] = stats
    _cache_updated_at[cache_key] = time.monotonic()
    _cache_providers[cache_key] = StatisticsService.get_account_stats
    _set_cooldown(callback.from_user.id, account.id)

    if not stats.get("success"):
        await bot.edit_message_text(
            "📊 <b>Статистика</b>\n"
            f"{_separator('Статистика')}\n"
            "❌ Не удалось обновить данные аккаунта.\n\n"
            "Проверьте подключение и попробуйте снова.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.account_error(account.id, s=s),
        )
        return

    await _render_stats(
        callback.message.chat.id,
        callback.message.message_id,
        callback.from_user.id,
        account,
        stats,
        bot,
    )


async def _show_active_orders(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    if callback.id != "fake":
        await callback.answer()

    page, page_requested = _callback_page(callback)

    account = await _get_account_by_callback(callback)
    if not account:
        return

    cache_key = (callback.from_user.id, account.id, "orders")
    if (
        page_requested
        or _cache_is_fresh(cache_key, StatisticsService.get_active_orders)
    ) and cache_key in _operation_lists_cache:
        orders = list(_operation_lists_cache[cache_key])
        username = account.username
        fp_id = account.funpay_user_id
    else:
        await bot.edit_message_text(
            "📦 <b>Активные заказы</b>\n⏳ Загружаем активные заказы…",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        )
        data = await _run_statistics_call(StatisticsService.get_active_orders, account)
        if not data.get("success"):
            await bot.edit_message_text(
                "📦 <b>Активные заказы</b>\n"
                "❌ Не удалось загрузить заказы.\n\n"
                "Попробуйте открыть раздел ещё раз.",
                chat_id=callback.message.chat.id, message_id=callback.message.message_id,
                reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            )
            return

        orders = list(data.get("orders", []))
        username = data.get("username", account.username)
        fp_id = data.get("user_id", account.funpay_user_id)
        _operation_lists_cache[cache_key] = orders
        _cache_updated_at[cache_key] = time.monotonic()
        _cache_providers[cache_key] = StatisticsService.get_active_orders

    for o in orders:
        oid = o.get("order_id")
        if oid:
            order_key = (callback.from_user.id, account.id, oid)
            _orders_cache[order_key] = o
            _order_cache_updated_at[order_key] = time.monotonic()
            _order_cache_providers[order_key] = StatisticsService.get_active_orders

    account_context = await _account_context_line(
        callback.from_user.id,
        username,
        fp_id,
    )

    if not orders:
        await bot.edit_message_text(
            "📦 <b>Активные заказы</b>\n"
            f"{_separator('Активные заказы')}\n"
            f"{account_context}"
            "Активных заказов пока нет.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    total_pages = max(1, (len(orders) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    page_orders = orders[start_idx:end_idx]

    text = (
        "📦 <b>Активные заказы</b>\n"
        f"{_separator('Активные заказы')}\n"
        f"{account_context}"
        f"📋 Всего: {_mono(len(orders))}"
    )
    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.active_orders(account.id, page_orders, page, total_pages, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_recent_sales(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    if callback.id != "fake":
        await callback.answer()
    page, page_requested = _callback_page(callback)
    account = await _get_account_by_callback(callback)
    if not account:
        return

    cache_key = (callback.from_user.id, account.id, "sales")
    if (
        page_requested
        or _cache_is_fresh(cache_key, StatisticsService.get_recent_sales)
    ) and cache_key in _operation_lists_cache:
        sales = list(_operation_lists_cache[cache_key])
        username = account.username
        fp_id = account.funpay_user_id
    else:
        await bot.edit_message_text(
            _LOADING_EMOJI,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        )
        data = await _run_statistics_call(StatisticsService.get_recent_sales, account)
        if not data.get("success"):
            await bot.edit_message_text(
                "✅ <b>Продажи</b>\n"
                "❌ Не удалось загрузить продажи.\n\n"
                "Попробуйте открыть раздел ещё раз.",
                chat_id=callback.message.chat.id, message_id=callback.message.message_id,
                reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            )
            return

        sales = list(data.get("sales", [])[:MAX_HISTORY_ITEMS])
        username = data.get("username", account.username)
        fp_id = data.get("user_id", account.funpay_user_id)
        _operation_lists_cache[cache_key] = sales
        _cache_updated_at[cache_key] = time.monotonic()
        _cache_providers[cache_key] = StatisticsService.get_recent_sales

    for o in sales:
        oid = o.get("order_id")
        if oid:
            order_key = (callback.from_user.id, account.id, oid)
            _orders_cache[order_key] = o
            _order_cache_updated_at[order_key] = time.monotonic()
            _order_cache_providers[order_key] = StatisticsService.get_recent_sales

    account_context = await _account_context_line(
        callback.from_user.id,
        username,
        fp_id,
    )

    if not sales:
        await bot.edit_message_text(
            "✅ <b>Продажи</b>\n"
            f"{_separator('Продажи')}\n"
            f"{account_context}"
            "Продаж пока нет.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    total_pages = max(1, (len(sales) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * PAGE_SIZE
    page_sales = sales[start_idx:start_idx + PAGE_SIZE]
    text = (
        "✅ <b>Продажи</b>\n"
        f"{_separator('Продажи')}\n"
        f"{account_context}"
        f"📋 Всего: {_mono(len(sales))}"
    ).rstrip()
    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.recent_sales(
            account.id, page_sales, page, total_pages, s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_recent_refunds(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    if callback.id != "fake":
        await callback.answer()
    page, page_requested = _callback_page(callback)
    account = await _get_account_by_callback(callback)
    if not account:
        return

    cache_key = (callback.from_user.id, account.id, "refunds")
    if (
        page_requested
        or _cache_is_fresh(cache_key, StatisticsService.get_recent_refunds)
    ) and cache_key in _operation_lists_cache:
        refunds = list(_operation_lists_cache[cache_key])
        username = account.username
        fp_id = account.funpay_user_id
    else:
        await bot.edit_message_text(
            _LOADING_EMOJI,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        )
        data = await _run_statistics_call(StatisticsService.get_recent_refunds, account)
        if not data.get("success"):
            await bot.edit_message_text(
                "↩️ <b>Возвраты</b>\n"
                "❌ Не удалось загрузить возвраты.\n\n"
                "Попробуйте открыть раздел ещё раз.",
                chat_id=callback.message.chat.id, message_id=callback.message.message_id,
                reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            )
            return

        refunds = list(data.get("refunds", [])[:MAX_HISTORY_ITEMS])
        username = data.get("username", account.username)
        fp_id = data.get("user_id", account.funpay_user_id)
        _operation_lists_cache[cache_key] = refunds
        _cache_updated_at[cache_key] = time.monotonic()
        _cache_providers[cache_key] = StatisticsService.get_recent_refunds

    for o in refunds:
        oid = o.get("order_id")
        if oid:
            order_key = (callback.from_user.id, account.id, oid)
            _orders_cache[order_key] = o
            _order_cache_updated_at[order_key] = time.monotonic()
            _order_cache_providers[order_key] = StatisticsService.get_recent_refunds

    account_context = await _account_context_line(
        callback.from_user.id,
        username,
        fp_id,
    )

    if not refunds:
        await bot.edit_message_text(
            "↩️ <b>Возвраты</b>\n"
            f"{_separator('Возвраты')}\n"
            f"{account_context}"
            "Возвратов пока нет.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    total_pages = max(1, (len(refunds) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * PAGE_SIZE
    page_refunds = refunds[start_idx:start_idx + PAGE_SIZE]
    text = (
        "↩️ <b>Возвраты</b>\n"
        f"{_separator('Возвраты')}\n"
        f"{account_context}"
        f"📋 Всего: {_mono(len(refunds))}"
    ).rstrip()
    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.recent_refunds(
            account.id, page_refunds, page, total_pages, s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_order_detail(callback: CallbackQuery, bot: Bot, back_to: str = "orders"):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    parts = callback.data.split(":")
    if len(parts) < 3:
        return
    try:
        account_id = int(parts[1])
    except ValueError:
        return

    current_page = 1
    if len(parts) > 3:
        try:
            current_page = int(parts[-1])
            order_id = ":".join(parts[2:-1])
        except ValueError:
            order_id = ":".join(parts[2:])
            current_page = 1
    else:
        order_id = parts[2]

    if not order_id or order_id == "None":
        await bot.edit_message_text(
            s.err_not_found,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.order_detail_back(account_id, back_to, current_page, s=s),
        )
        return

    from services.account_service import AccountService
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        return

    order_cache_key = (callback.from_user.id, account_id, order_id)
    cached = _orders_cache.get(order_cache_key)
    cached_at = _order_cache_updated_at.get(order_cache_key, 0.0)
    cached_provider = _order_cache_providers.get(order_cache_key)
    valid_cache_providers = {
        StatisticsService.get_active_orders,
        StatisticsService.get_recent_sales,
        StatisticsService.get_recent_refunds,
        StatisticsService.get_order_detail,
    }
    if (
        cached
        and cached.get("buyer_id")
        and cached_provider in valid_cache_providers
        and time.monotonic() - cached_at < CACHE_TTL_SECONDS
    ):
        data = {"success": True, "order": dict(cached)}
    else:
        await bot.edit_message_text(
            _LOADING_EMOJI,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        )
        data = await _run_statistics_call(StatisticsService.get_order_detail, account, order_id)
    if not data.get("success"):
        error_msg = data.get("error", "Неизвестная ошибка")
        logger.error(f"Ошибка загрузки заказа {order_id}: {error_msg}")
        await bot.edit_message_text(
            "📦 <b>Данные операции</b>\n"
            f"{_separator('Данные операции')}\n"
            "❌ Не удалось загрузить данные.\n\n"
            "Попробуйте открыть операцию ещё раз.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.order_detail_back(account_id, back_to, current_page, s=s),
        )
        return

    order = data["order"]
    if cached:
        if not order.get("date") and cached.get("date"):
            order["date"], order["time"] = _split_date_time(
                cached["date"], cached.get("time")
            )
        if not order.get("buyer") and cached.get("buyer"):
            order["buyer"] = cached["buyer"]
        if not order.get("price") and cached.get("price"):
            order["price"] = cached["price"]
            order["currency"] = cached.get("currency", "₽")
        for field in (
            "buyer_id", "lot_url", "lot_id", "offer_id", "url",
            "lot_name", "description",
        ):
            if not order.get(field) and cached.get(field):
                order[field] = cached[field]

    _orders_cache[order_cache_key] = order
    _order_cache_updated_at[order_cache_key] = time.monotonic()
    _order_cache_providers[order_cache_key] = StatisticsService.get_order_detail

    status_map = {
        "paid": "Ожидает подтверждения",
        "closed": "Завершён",
        "refunded": "Возвращён",
    }
    status_emoji_map = {
        "paid": "📦",
        "closed": "✅",
        "refunded": "↩️",
    }
    status = order.get("status", "paid")
    status_text = status_map.get(status, status)
    title_emoji = status_emoji_map.get(status, "📦")

    lot_name = order.get("lot_name") or order.get("description") or "Заказ"
    title_text = _mono(lot_name)
    order_url = _absolute_funpay_url(order.get("url"))
    if not order_url:
        order_url = f"https://funpay.com/orders/{order_id}/"
    order_link = _linked_text(
        f"#{order.get('order_id', '')}",
        order_url,
    )
    buyer_link = _profile_link(
        order.get("buyer") or "—",
        order.get("buyer_id"),
    )

    price_val = order.get("price", 0)
    price_currency = order.get("currency", "₽")
    price_formatted = _fmt_price(price_val, price_currency)

    date_str, time_str = _split_date_time(order.get("date"), order.get("time"))
    operation_title = {
        "paid": "Заказ",
        "closed": "Продажа",
        "refunded": "Возврат",
    }.get(status, "Операция")

    text = (
        f"{title_emoji} <b>{operation_title}</b>\n"
        f"{_separator(operation_title)}\n"
        f"🏷 Лот: {title_text}\n"
        f"🆔 Заказ: {order_link}\n"
        f"👤 Покупатель: {buyer_link}\n"
        f"💰 Сумма: {_mono(price_formatted)}\n"
        f"📅 Дата: {_mono(date_str)}\n"
        f"🕐 Время: {_mono(time_str)}\n"
        f"{_separator('Статус')}\n"
        f"📌 Статус: {_mono(status_text)}"
    )

    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.order_detail_back(
            account_id,
            back_to,
            current_page,
            order_id=order_id,
            order_url=order_url,
            show_refund=status != "refunded",
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _show_lot_stats(
    callback: CallbackQuery,
    bot: Bot,
    from_cache: bool = False,
    page_override: int | None = None,
):
    s = get_strings(callback.from_user.id)
    if getattr(callback, "id", None) != "fake":
        await callback.answer()
    account = await _get_account_by_callback(callback)
    if not account:
        return

    cache_key = (callback.from_user.id, account.id)
    callback_page, page_requested = _callback_page(callback)
    requested_page = page_override or callback_page
    lots_cache_key = (*cache_key, "lots")
    if (
        from_cache
        or page_requested
        or _cache_is_fresh(lots_cache_key, StatisticsService.get_lot_stats)
    ) and cache_key in _lots_cache:
        lots = list(_lots_cache[cache_key])
        username = account.username
        fp_id = account.funpay_user_id
    else:
        await bot.edit_message_text(
            _LOADING_EMOJI,
            chat_id=callback.message.chat.id,
            message_id=callback.message.message_id,
        )
        data = await _run_statistics_call(StatisticsService.get_lot_stats, account)
        if not data.get("success"):
            await bot.edit_message_text(
                "🏷 <b>Статистика</b>\n"
                f"{_separator('Статистика')}\n"
                "❌ Не удалось загрузить данные лотов.\n\n"
                "Попробуйте открыть раздел ещё раз.",
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            )
            return

        lots = list(data.get("lots", []))
        username = data.get("username", account.username)
        fp_id = data.get("user_id", account.funpay_user_id)

    account_context = await _account_context_line(
        callback.from_user.id,
        username,
        fp_id,
    )
    sort_by = _lot_sort.get(cache_key, "sales")

    if sort_by == "revenue":
        lots.sort(key=lambda x: x.get("revenue_all", 0), reverse=True)
    elif sort_by == "refunds":
        lots.sort(key=lambda x: x.get("refunds_all", 0), reverse=True)
    else:
        lots.sort(key=lambda x: x.get("sales_all", 0), reverse=True)

    _lots_cache[cache_key] = lots
    _cache_updated_at[lots_cache_key] = time.monotonic()
    _cache_providers[lots_cache_key] = StatisticsService.get_lot_stats

    if not lots:
        await bot.edit_message_text(
            "🏷 <b>Статистика</b>\n"
            f"{_separator('Статистика')}\n"
            f"{account_context}"
            "Данных по лотам пока нет.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.empty_list_back(account.id, s=s),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    lots = lots[:MAX_HISTORY_ITEMS]
    total_pages = max(1, (len(lots) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(requested_page, total_pages))
    start_index = (page - 1) * PAGE_SIZE
    page_lots = lots[start_index:start_index + PAGE_SIZE]

    text = (
        "🏷 <b>Статистика</b>\n"
        f"{_separator('Статистика')}\n"
        f"{account_context}"
        f"📋 Всего: {_mono(len(lots))}"
    )
    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.lot_stats(
            account.id,
            page_lots,
            sort_by,
            page,
            total_pages,
            start_index,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _sort_lots(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    if len(parts) < 3:
        await callback.answer()
        return
    try:
        account_id = int(parts[1])
    except ValueError:
        await callback.answer()
        return
    sort_by = parts[2]
    try:
        page = int(parts[3]) if len(parts) > 3 else 1
    except ValueError:
        page = 1

    cache_key = (callback.from_user.id, account_id)
    _lot_sort[cache_key] = sort_by

    await _show_lot_stats(callback, bot, from_cache=True, page_override=page)


async def _show_lot_detail(callback: CallbackQuery, bot: Bot):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    parts = callback.data.split(":")
    if len(parts) < 3:
        return
    try:
        account_id = int(parts[1])
        lot_index = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 1
    except ValueError:
        return

    cache_key = (callback.from_user.id, account_id)
    lots = _lots_cache.get(cache_key, [])
    if lot_index >= len(lots):
        await bot.edit_message_text(
            s.err_not_found,
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.lot_detail(account_id, page, s=s),
        )
        return

    lot = lots[lot_index]
    desc = lot.get("description", "Лот")
    currency = "₽"

    text = (
        "🏷 <b>Лот</b>\n"
        f"{_separator('Лот')}\n"
        f"🎮 Название: {_mono(desc)}\n\n"
        "✅ <b>Продажи</b>\n"
        f"{_separator('Продажи')}\n"
        f"{_stat_line('Сегодня', lot.get('sales_day', 0), lot.get('revenue_day', 0), currency)}\n"
        f"{_stat_line('За неделю', lot.get('sales_week', 0), lot.get('revenue_week', 0), currency)}\n"
        f"{_stat_line('За месяц', lot.get('sales_month', 0), lot.get('revenue_month', 0), currency)}\n"
        f"{_stat_line('За всё время', lot.get('sales_all', 0), lot.get('revenue_all', 0), currency)}\n\n"
        "↩️ <b>Возвраты</b>\n"
        f"{_separator('Возвраты')}\n"
        f"{_stat_line('Сегодня', lot.get('refunds_day', 0), lot.get('refunds_sum_day', 0), currency)}\n"
        f"{_stat_line('За неделю', lot.get('refunds_week', 0), lot.get('refunds_sum_week', 0), currency)}\n"
        f"{_stat_line('За месяц', lot.get('refunds_month', 0), lot.get('refunds_sum_month', 0), currency)}\n"
        f"{_stat_line('За всё время', lot.get('refunds_all', 0), lot.get('refunds_sum_all', 0), currency)}"
    )

    await bot.edit_message_text(
        text, chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.lot_detail(account_id, page, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


def _combined_stats_text(active_accounts: list, combined: dict) -> str:
    currency = combined.get("currency", "₽")
    sales = combined.get("sales_stats", {})
    refunds = combined.get("refund_stats", {})
    updated = combined.get("updated_at")
    updated_text = updated.strftime("%H:%M:%S") if updated else "—"

    account_lines = []
    for item in combined.get("per_account", []):
        account_link = _profile_link(item.get("username", "Аккаунт"), item.get("user_id"))
        suffix = "" if item.get("success") else " — данные недоступны"
        account_lines.append(f"• {account_link}{suffix}")
    accounts_text = "\n".join(account_lines) or "• Нет доступных данных"

    text = (
        "📊 <b>Общая статистика</b>\n"
        f"{_separator('Общая статистика')}\n"
        f"👥 Аккаунтов: {_mono(len(active_accounts))}\n"
        f"{accounts_text}\n\n"
        "💰 <b>Итого</b>\n"
        f"{_separator('Итого')}\n"
        f"💰 Баланс: {_mono(_fmt_price(combined.get('total_balance', 0), currency))}\n"
        f"📦 Активных заказов: {_mono(combined.get('total_active_orders', 0))}\n\n"
        "✅ <b>Продажи</b>\n"
        f"{_separator('Продажи')}\n"
        f"{_stat_line('Сегодня', sales.get('day', 0), sales.get('day_sum', 0), currency)}\n"
        f"{_stat_line('За неделю', sales.get('week', 0), sales.get('week_sum', 0), currency)}\n"
        f"{_stat_line('За месяц', sales.get('month', 0), sales.get('month_sum', 0), currency)}\n"
        f"{_stat_line('За всё время', sales.get('all', 0), sales.get('all_sum', 0), currency)}\n\n"
        "↩️ <b>Возвраты</b>\n"
        f"{_separator('Возвраты')}\n"
        f"{_stat_line('Сегодня', refunds.get('day', 0), refunds.get('day_sum', 0), currency)}\n"
        f"{_stat_line('За неделю', refunds.get('week', 0), refunds.get('week_sum', 0), currency)}\n"
        f"{_stat_line('За месяц', refunds.get('month', 0), refunds.get('month_sum', 0), currency)}\n"
        f"{_stat_line('За всё время', refunds.get('all', 0), refunds.get('all_sum', 0), currency)}"
    )

    total_month_revenue = float(sales.get("month_sum", 0) or 0)
    successful_accounts = [
        item for item in combined.get("per_account", []) if item.get("success")
    ]
    if total_month_revenue > 0 and len(successful_accounts) > 1:
        text += (
            "\n\n📊 <b>Доля за месяц</b>\n"
            f"{_separator('Доля за месяц')}\n"
        )
        for item in successful_accounts:
            revenue = float(item.get("revenue_month", 0) or 0)
            percent = round(revenue / total_month_revenue * 100)
            filled = max(0, min(10, round(percent / 10)))
            bar = "█" * filled + "░" * (10 - filled)
            account_summary = (
                f"{item.get('sales_month', 0)} продаж • "
                f"{_fmt_price(revenue, currency)} • {percent}%"
            )
            text += (
                f"👤 {_safe(item.get('username', 'Аккаунт'))}\n"
                f"{_mono(account_summary)}\n"
                f"{bar}\n"
            )

    return (
        text
        + f"\n\n{_separator('Обновлено')}\n"
        + f"🕐 Обновлено: {_mono(updated_text)}"
    )


async def _show_combined_stats(callback: CallbackQuery, bot: Bot, force_refresh: bool = False):
    s = get_strings(callback.from_user.id)
    await callback.answer()

    await bot.edit_message_text(
        _LOADING_EMOJI,
        chat_id=callback.message.chat.id, message_id=callback.message.message_id,
    )

    accounts = await StatisticsService.get_user_accounts(callback.from_user.id)
    active_accounts = [a for a in accounts if a.status != AccountStatus.PAUSED]

    if not active_accounts:
        await bot.edit_message_text(
            "📊 <b>Общая статистика</b>\n"
            f"{_separator('Общая статистика')}\n"
            "Нет активных аккаунтов.",
            chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            reply_markup=StatisticsKeyboards.combined_stats(s=s),
        )
        return

    combined = await _run_statistics_call(StatisticsService.get_combined_stats, active_accounts)
    await bot.edit_message_text(
        _combined_stats_text(active_accounts, combined),
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.combined_stats(s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def _start_orders_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    s = get_strings(callback.from_user.id)
    await callback.answer()
    parts = callback.data.split(":")
    if len(parts) < 5:
        return
    try:
        list_kind = parts[1]
        account_id = int(parts[2])
        total_pages = int(parts[3])
        current_page = int(parts[4])
    except ValueError:
        return
    if list_kind not in {"orders", "sales", "refunds", "lots"}:
        return

    await state.set_state(StatisticsSG.waiting_orders_page)
    await state.update_data(
        list_kind=list_kind,
        account_id=account_id,
        total_pages=total_pages,
        current_page=current_page,
        prompt_message_id=callback.message.message_id,
    )

    await bot.edit_message_text(
        "📄 <b>Перейти на страницу</b>\n"
        f"{_separator('Перейти на страницу')}\n"
        f"Всего страниц: {_mono(total_pages)}\n\n"
        "Отправьте номер нужной страницы.",
        chat_id=callback.message.chat.id, message_id=callback.message.message_id,
        reply_markup=StatisticsKeyboards.orders_page_input_cancel(
            account_id,
            list_kind,
            current_page,
            s=s,
        ),
    )


async def _process_orders_page_input(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    state_data = await state.get_data()
    list_kind = state_data.get("list_kind", "orders")
    account_id = state_data.get("account_id")
    total_pages = state_data.get("total_pages", 1)
    current_page = state_data.get("current_page", 1)
    prompt_message_id = state_data.get("prompt_message_id")

    if not account_id:
        await state.clear()
        s = get_strings(user_id)
        await message.answer(s.err_account_not_found)
        return

    s = get_strings(user_id)
    try:
        page = int(message.text.strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except ValueError:
        try:
            await bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass
        if prompt_message_id:
            await bot.edit_message_text(
                "📄 <b>Перейти на страницу</b>\n"
                f"{_separator('Перейти на страницу')}\n"
                f"❌ Введите число от {_mono(1)} до {_mono(total_pages)}.",
                chat_id=message.chat.id,
                message_id=prompt_message_id,
                reply_markup=StatisticsKeyboards.orders_page_input_cancel(
                    account_id,
                    list_kind,
                    current_page,
                    s=s,
                ),
            )
        return

    await state.clear()
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not prompt_message_id:
        msg = await message.answer(_LOADING_EMOJI)
    else:
        from types import SimpleNamespace
        msg = SimpleNamespace(chat=message.chat, message_id=prompt_message_id)

    from types import SimpleNamespace
    fake_call = SimpleNamespace()
    fake_call.from_user = message.from_user
    fake_call.message = msg
    prefixes = {
        "orders": StatisticsKeyboards.ACTIVE_ORDERS,
        "sales": StatisticsKeyboards.RECENT_SALES,
        "refunds": StatisticsKeyboards.RECENT_REFUNDS,
        "lots": StatisticsKeyboards.LOT_STATS,
    }
    fake_call.data = f"{prefixes[list_kind]}:{account_id}:{page}"
    fake_call.id = "fake"

    async def _noop_answer(*a, **kw):
        pass
    fake_call.answer = _noop_answer

    handlers = {
        "orders": _show_active_orders,
        "sales": _show_recent_sales,
        "refunds": _show_recent_refunds,
    }
    if list_kind == "lots":
        await _show_lot_stats(fake_call, bot, from_cache=True, page_override=page)
    else:
        await handlers[list_kind](fake_call, bot)
