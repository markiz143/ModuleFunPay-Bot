import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import escape
from math import ceil
from time import monotonic
from typing import Any

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, LinkPreviewOptions
from aiogram.fsm.context import FSMContext
from sqlalchemy import case, func, or_

from database.models import AccountSettings, AutoRefundLog, DeliveryLog, RaiseLog
from database.session import get_session_sync
from services.account_service import AccountService
from services.lot_publisher import validate_text
from services.settings_service import SettingsService
from services.timezone_defaults import (
    local_day_bounds_utc,
    timezone_for_settings,
    to_account_time,
)
from telegram.keyboards.settings_lots_kb import LotsKeyboards
from telegram.handlers.settings.ui import (
    settings_screen,
    settings_error,
    settings_text,
    show_settings_loading,
    show_settings_message_loading,
)
from telegram.settings_account_guard import settings_account_is_available, show_settings_account_unavailable
from telegram.locales import get_strings
from telegram.states import AutoRaiseSG, LotSG, StateData

logger = logging.getLogger("handlers.settings.lots")

router = Router()

LOTS_CACHE_TTL_SECONDS = 600.0
RAISE_LOGS_PER_PAGE = 10
MSK = timezone(timedelta(hours=3))
_lots_cache: dict[int, tuple[float, tuple[dict[str, Any], ...]]] = {}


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


def _lot_title_link(lot_id: int, lot_name: str) -> str:
    lot_url = f"https://funpay.com/lots/offer?id={lot_id}"
    return (
        f'<a href="{escape(lot_url, quote=True)}">'
        f"{escape(str(lot_name))}</a>"
    )


def _log_date_label(
    created_at: datetime | None,
    account_timezone=timezone.utc,
    *,
    now: datetime | None = None,
) -> tuple[object, str]:
    if not created_at:
        return "unknown", "Без даты"
    local_created_at = to_account_time(created_at, account_timezone)
    log_date = local_created_at.date()
    today = (
        to_account_time(now, account_timezone).date()
        if now is not None
        else datetime.now(account_timezone).date()
    )
    if log_date == today:
        return log_date, "Сегодня"
    if log_date == today - timedelta(days=1):
        return log_date, "Вчера"
    return log_date, local_created_at.strftime("%d.%m.%Y")


def _render_raise_logs(
    logs: list[RaiseLog],
    account_timezone=timezone.utc,
) -> str:
    title = "📜 <b>Логи автоподнятия</b>"
    if not logs:
        return title

    groups: list[tuple[str, list[str]]] = []
    last_key: object = object()
    for log in logs:
        key, label = _log_date_label(log.created_at, account_timezone)
        time_text = (
            to_account_time(log.created_at, account_timezone).strftime("%H:%M")
            if log.created_at
            else "--:--"
        )
        lots_raised = int(log.lots_raised or 0)
        lots_skipped = int(log.lots_skipped or 0)
        lines = [
            (
                f"<code>{time_text}</code>  "
                f"{'✅ Лоты подняты' if lots_raised else 'ℹ️ Поднятие пропущено'}"
            ),
            f"· Категория: <code>{escape(log.category_name or 'не сохранена')}</code>",
            f"· Поднято: <code>{lots_raised} шт.</code>",
        ]
        if lots_skipped:
            lines.append(f"· Пропущено: <code>{lots_skipped} шт.</code>")
        block = "\n".join(lines)
        if not groups or key != last_key:
            groups.append((label, [block]))
            last_key = key
        else:
            groups[-1][1].append(block)

    return title + "\n\n" + "\n\n".join(
        f"📅 <b>{label}</b>\n" + "\n\n".join(blocks)
        for label, blocks in groups
    )


def _format_price(value: object, currency: str) -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    if amount.is_integer():
        number = f"{int(amount):,}".replace(",", " ")
    else:
        number = f"{amount:,.2f}".replace(",", " ")
    return f"{number} {escape(str(currency or '₽'))}"


def _render_lot_detail_text(
    *,
    lot_id: int,
    lot_name: str,
    price: str,
    delivery_count: int,
    sales_count: int,
    sales_sum: object,
    currency: str,
) -> str:
    delivery_text = f"🟢 ({int(delivery_count)} шт.)" if delivery_count > 0 else "нет"
    sales_text = f"{int(sales_count)} ({_format_price(sales_sum, currency)})"
    return (
        f"📦 {_lot_title_link(lot_id, lot_name)}\n\n"
        f"💲 Цена: <code>{escape(price)}</code>\n"
        f"🤖 Автовыдача: <code>{delivery_text}</code>\n"
        f"📊 Продаж: <code>{sales_text}</code>"
    )


def _lot_statistics_periods(
    now: datetime | None = None,
    account_id: int | None = None,
) -> tuple[tuple[str, datetime | None], ...]:
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)
    from services.timezone_defaults import account_timezone, calendar_period_start_utc

    local_tz = account_timezone(account_id) if account_id is not None else MSK
    return (
        ("day", calendar_period_start_utc("day", local_tz, now=now_utc)),
        ("week", calendar_period_start_utc("week", local_tz, now=now_utc)),
        ("month", calendar_period_start_utc("month", local_tz, now=now_utc)),
        ("all", None),
    )


def _aggregate_lot_model(
    session,
    model,
    *,
    account_id: int,
    lot_id: int,
    lot_name: str,
    status_condition,
    periods: tuple[tuple[str, datetime | None], ...],
) -> dict[str, tuple[int, float]]:
    lot_id_value: int | str = (
        str(lot_id) if model is AutoRefundLog else lot_id
    )
    columns = []
    for _, start in periods:
        if start is None:
            count_column = func.count(model.id)
            amount_column = func.coalesce(func.sum(model.amount), 0.0)
        else:
            condition = model.created_at >= start
            count_column = func.sum(case((condition, 1), else_=0))
            amount_column = func.coalesce(
                func.sum(
                    case(
                        (condition, func.coalesce(model.amount, 0.0)),
                        else_=0.0,
                    )
                ),
                0.0,
            )
        columns.extend((count_column, amount_column))

    row = (
        session.query(*columns)
        .filter(
            model.account_id == account_id,
            status_condition,
            or_(
                model.lot_id == lot_id_value,
                model.lot_name == lot_name,
            ),
        )
        .one()
    )
    result: dict[str, tuple[int, float]] = {}
    for index, (key, _) in enumerate(periods):
        result[key] = (
            int(row[index * 2] or 0),
            float(row[index * 2 + 1] or 0),
        )
    return result


def _get_lot_statistics(
    account_id: int,
    lot_id: int,
    lot_name: str,
    *,
    now: datetime | None = None,
) -> dict[str, dict[str, tuple[int, float]]]:
    periods = _lot_statistics_periods(now, account_id)
    with get_session_sync() as session:
        sales = _aggregate_lot_model(
            session,
            DeliveryLog,
            account_id=account_id,
            lot_id=lot_id,
            lot_name=lot_name,
            status_condition=DeliveryLog.status == "success",
            periods=periods,
        )
        refunds = _aggregate_lot_model(
            session,
            AutoRefundLog,
            account_id=account_id,
            lot_id=lot_id,
            lot_name=lot_name,
            status_condition=AutoRefundLog.refund_status == "success",
            periods=periods,
        )
    return {"sales": sales, "refunds": refunds}


def _lot_stat_line(
    label: str,
    value: tuple[int, float],
    currency: str,
) -> str:
    count, amount = value
    return (
        f"{label}: "
        f"<code>{int(count)} ({_format_price(amount, currency)})</code>"
    )


def _render_lot_statistics(
    *,
    lot_id: int,
    lot_name: str,
    currency: str,
    statistics: dict[str, dict[str, tuple[int, float]]],
) -> str:
    sales = statistics["sales"]
    refunds = statistics["refunds"]
    return (
        "📊 <b>Статистика лота</b>\n\n"
        "✅ <b>Продажи</b>\n"
        f"{_lot_stat_line('Сегодня', sales['day'], currency)}\n"
        f"{_lot_stat_line('За неделю', sales['week'], currency)}\n"
        f"{_lot_stat_line('За месяц', sales['month'], currency)}\n"
        f"{_lot_stat_line('За всё время', sales['all'], currency)}\n\n"
        "↩️ <b>Возвраты</b>\n"
        f"{_lot_stat_line('Сегодня', refunds['day'], currency)}\n"
        f"{_lot_stat_line('За неделю', refunds['week'], currency)}\n"
        f"{_lot_stat_line('За месяц', refunds['month'], currency)}\n"
        f"{_lot_stat_line('За всё время', refunds['all'], currency)}"
    )


def _account_link(account) -> str:
    if account.funpay_user_id:
        url = f"https://funpay.com/users/{account.funpay_user_id}/"
        return f'<a href="{url}">{account.username}</a>'
    return account.username


def _get_fp_account(account):
    from services.encryption_service import get_encryption_service
    from funpay_api.account import Account, parse_proxy
    encryption = get_encryption_service()
    golden_key = encryption.decrypt(account.golden_key_encrypted)
    proxy = None
    if account.proxy_encrypted:
        proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
    fp = Account(golden_key=golden_key, proxy=proxy)
    fp.get()
    return fp


def _copy_lots(lots: list[dict[str, Any]] | tuple[dict[str, Any], ...]):
    return [dict(lot) for lot in lots]


def _get_cached_lots(
    account_id: int,
    *,
    include_expired: bool = False,
) -> list[dict[str, Any]] | None:
    entry = _lots_cache.get(account_id)
    if entry is None:
        return None
    cached_at, lots = entry
    if not include_expired and monotonic() - cached_at >= LOTS_CACHE_TTL_SECONDS:
        return None
    return _copy_lots(lots)


def _store_lots_cache(
    account_id: int,
    lots: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    copied = tuple(dict(lot) for lot in lots)
    _lots_cache[account_id] = (monotonic(), copied)
    return _copy_lots(copied)


def _invalidate_lots_cache(account_id: int) -> None:
    _lots_cache.pop(account_id, None)


def _cached_lot_name(account_id: int, lot_id: int) -> str | None:
    lots = _get_cached_lots(account_id, include_expired=True) or []
    for lot in lots:
        try:
            cached_lot_id = int(lot.get("lot_id", 0))
        except (TypeError, ValueError):
            continue
        if cached_lot_id == lot_id:
            name = lot.get("description") or lot.get("name")
            return str(name) if name else None
    return None


def _lot_search_id(query: str) -> int | None:
    raw_query = query.strip()
    if re.fullmatch(r"\d+", raw_query):
        return int(raw_query)
    match = re.search(
        r"(?:[?&](?:id|offer)=|/offer/)(\d+)",
        raw_query,
        flags=re.IGNORECASE,
    )
    return int(match.group(1)) if match else None


def _normalize_lot_search(value: str) -> str:
    normalized = value.casefold().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", normalized))


def _match_lots(lots: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    lot_id = _lot_search_id(query)
    if lot_id is not None:
        return [
            lot
            for lot in lots
            if str(lot.get("lot_id", "")).isdigit()
            and int(lot["lot_id"]) == lot_id
        ]

    normalized_query = _normalize_lot_search(query)
    if not normalized_query:
        return []

    query_tokens = set(normalized_query.split())
    ranked: list[tuple[float, str, int, dict[str, Any]]] = []
    for lot in lots:
        name = str(lot.get("description") or lot.get("name") or "")
        normalized_name = _normalize_lot_search(name)
        if not normalized_name:
            continue

        if normalized_name == normalized_query:
            score = 3.0
        elif normalized_query in normalized_name:
            score = 2.0 - (normalized_name.find(normalized_query) / 1000)
        else:
            name_tokens = set(normalized_name.split())
            token_overlap = (
                len(query_tokens & name_tokens) / len(query_tokens)
                if query_tokens
                else 0.0
            )
            similarity = SequenceMatcher(
                None,
                normalized_query,
                normalized_name,
            ).ratio()
            token_similarity = max(
                (
                    SequenceMatcher(None, query_token, name_token).ratio()
                    for query_token in query_tokens
                    for name_token in name_tokens
                ),
                default=0.0,
            )
            if token_overlap < 0.5 and similarity < 0.45 and token_similarity < 0.72:
                continue
            score = max(similarity, token_similarity) + token_overlap

        try:
            item_lot_id = int(lot.get("lot_id", 0))
        except (TypeError, ValueError):
            item_lot_id = 0
        ranked.append((score, name.casefold(), item_lot_id, lot))

    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [dict(item[3]) for item in ranked]


def _sections_used_before(account_id: int) -> list[int]:
    """FunPay sections the bot already met: published lots and the auto-raise list."""
    from database.models import AutoRaiseCategoryState
    from database.session import get_session_sync
    from services.lot_publisher import recent_categories

    nodes = [int(item["node"]) for item in recent_categories(account_id)]
    try:
        with get_session_sync() as session:
            rows = session.query(AutoRaiseCategoryState.subcategory_ids).filter_by(account_id=account_id).all()
        nodes += [int(node) for row in rows for node in json.loads(row[0] or "[]")]
    except Exception as error:
        logger.info("Auto-raise sections unavailable: %s", type(error).__name__)
    return nodes


def _profile_and_inactive_lots(fp, account_id: int) -> list[dict[str, Any]]:
    from services import lots_inventory

    def fetch_trade(node: int) -> str:
        return fp.method("get", f"lots/{node}/trade", raise_not_200=False).content.decode(errors="ignore")

    profile_lots = fp.get_lots() or []
    lots_inventory.find_forgotten_lots(account_id, profile_lots, _sections_used_before(account_id), fetch_trade)
    return lots_inventory.merge_profile_lots(account_id, profile_lots, fetch_trade)


def _fetch_lots(account) -> list[dict[str, Any]]:
    fp = _get_fp_account(account)
    lots = _profile_and_inactive_lots(fp, account.id)
    return _store_lots_cache(account.id, lots)


async def _get_lots_for_callback(
    callback: CallbackQuery,
    account,
    *,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    if not force_refresh:
        cached = _get_cached_lots(account.id)
        if cached is not None:
            return cached
    await show_settings_loading(callback)
    return await asyncio.to_thread(_fetch_lots, account)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LP}:"))
async def handle_lots_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    if len(parts) == 2 or (len(parts) == 3 and parts[2] == "open"):
        if await state.get_state():
            await state.clear()
        await _show_lots_menu(callback, bot, force_refresh=len(parts) == 3)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:toggle:"))
async def handle_raise_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_raise(callback, bot)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:lots:"))
async def handle_raise_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_raise_lot_search(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:lot_toggle:"))
async def handle_raise_lot_toggle(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _toggle_raise_lot(callback, bot)


@router.callback_query(
    F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:log_date_input:")
)
async def handle_raise_log_date_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_raise_log_date_input(callback, bot, state)


@router.callback_query(
    F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:log_date_reset:")
)
async def handle_raise_log_date_reset(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _reset_raise_log_date(callback, bot, state)


@router.callback_query(
    F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:log_page_input:")
)
async def handle_raise_log_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_raise_log_page_input(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:log:"))
async def handle_raise_log(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _show_raise_log(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:log_clear:"))
async def handle_raise_log_clear(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        await callback.answer("Аккаунт не найден.", show_alert=True)
        return
    with get_session_sync() as session:
        deleted = session.query(RaiseLog).filter_by(account_id=account_id).delete()
        session.commit()
    await callback.answer(f"Удалено записей: {deleted}")
    callback = callback.model_copy(
        update={"data": f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:1"}
    )
    await _show_raise_log(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:lot:"))
async def handle_raise_lot(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if "lot_" not in callback.data:
        await _show_raise_lot_detail(callback, bot)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_RAISE}:"))
async def handle_raise(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if callback.data.count(":") == 1:
        await _show_raise(callback, bot)
    else:
        await callback.answer()


@router.callback_query(
    F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:search_page:")
)
async def handle_lot_search_page(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _show_lot_search_results(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:search:"))
async def handle_lot_search_start(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await _start_lot_search(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:refresh:"))
async def handle_lots_refresh(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await state.set_state(None)
    await _refresh_lots(callback, bot)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:price_ok:"))
async def handle_lot_price_ok(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _confirm_price(callback, bot, state)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:price:"))
async def handle_lot_price(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if "price_ok" not in callback.data:
        await _start_change_price(callback, bot, state)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:deact_confirm:"))
async def handle_deact_confirm(callback: CallbackQuery, bot: Bot, state: FSMContext):
    callback = callback.model_copy(
        update={
            "data": callback.data.replace(
                ":deact_confirm:",
                ":deact:",
                1,
            )
        }
    )
    await _deactivate_lot(callback, bot)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:deact:"))
async def handle_deact(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _deactivate_lot(callback, bot)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:del:"))
async def handle_lot_delete_ask(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = (callback.data or "").split(":")
    if len(parts) < 5 or not isinstance(callback.message, Message):
        await callback.answer()
        return
    account_id, lot_id, page = int(parts[2]), int(parts[3]), int(parts[4])
    await state.set_state(None)
    body = "Вы действительно хотите удалить лот? Это действие необратимо."
    goods = await SettingsService.get_products_count(account_id, lot_id)
    if goods:
        body += f"\n\n📦 Товары автовыдачи тоже удалятся: <code>{goods} шт.</code>"
    await callback.message.edit_text(
        settings_screen("🗑 <b>Удалить лот?</b>", body),
        reply_markup=LotsKeyboards.lot_delete_confirm(account_id, lot_id, page),
    )
    await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:delok:"))
async def handle_lot_delete(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = (callback.data or "").split(":")
    if len(parts) < 5 or not isinstance(callback.message, Message):
        await callback.answer()
        return
    account_id, lot_id, page = int(parts[2]), int(parts[3]), int(parts[4])
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        await callback.answer("Аккаунт не найден", show_alert=True)
        return
    await show_settings_loading(callback)

    def _delete() -> bool:
        fp = _get_fp_account(account)
        return bool(fp.delete_lot(lot_id))

    try:
        deleted = await asyncio.to_thread(_delete)
    except Exception as error:
        logger.warning("lot %s delete failed: %s", lot_id, type(error).__name__)
        deleted = False
    if not deleted:
        await callback.message.edit_text(
            settings_error("Лот не удалён", "FunPay не ответил. Попробуйте ещё раз через минуту."),
            reply_markup=LotsKeyboards.lot_delete_confirm(account_id, lot_id, page),
        )
        await callback.answer()
        return
    from services import lots_bulk, lots_inventory

    try:
        await asyncio.to_thread(lots_bulk.cleanup_deleted_lots, account_id, [lot_id])
    except Exception:
        logger.exception("[%s] cleanup after deleting lot %s failed", account_id, lot_id)
    lots_inventory.forget_lot(account_id, lot_id)
    cached_lots = _get_cached_lots(account_id, include_expired=True)
    if cached_lots is not None:
        _store_lots_cache(account_id, [lot for lot in cached_lots if str(lot.get("lot_id")) != str(lot_id)])
    else:
        _invalidate_lots_cache(account_id)
    await callback.message.edit_text(
        settings_screen("✅ <b>Лот удалён</b>", "Он полностью удалён с FunPay."),
        reply_markup=LotsKeyboards.lot_deleted(account_id, page),
    )
    await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:stats:"))
async def handle_lot_statistics(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    await state.set_state(None)
    await _show_lot_statistics(callback, bot)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:lot:"))
async def handle_lot_detail(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if "lot_" not in callback.data:
        await state.set_state(None)
        await _show_lot_detail(callback, bot)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:page_input:"))
async def handle_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _start_page_input(callback, bot, state)


_BULK_TITLES = {
    "off": "🙈 <b>Деактивация лотов</b>",
    "on": "👁 <b>Активация лотов</b>",
    "del": "🗑 <b>Удаление лотов</b>",
}
_BULK_DONE_LABEL = {"off": "✅ Выключено", "on": "✅ Включено", "del": "✅ Удалено"}


def _bulk_info(lots: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "total": len(lots),
        "all_inactive": bool(lots) and all(not lot.get("active", True) for lot in lots),
    }


def _bulk_progress_text(result, *, finished: bool = False) -> str:
    safe_total = max(1, int(result.total))
    percent = min(100, int(result.done * 100 / safe_total))
    filled = min(20, percent // 5)
    bar = "█" * filled + "░" * (20 - filled)
    title = _BULK_TITLES[result.action]
    if finished:
        title += " — остановлено" if (result.cancelled or result.paused_left) else " — готово"
    text = (
        f"{title}\n\n"
        f"<code>{bar}</code> <b>{percent}%</b>\n\n"
        f"Обработано: <code>{result.done}</code> / <code>{result.total}</code>\n"
        f"{_BULK_DONE_LABEL[result.action]}: <code>{result.changed}</code>\n"
        f"❌ Ошибок: <code>{result.failed}</code>"
    )
    if not finished:
        return text
    notes = []
    if result.kept_off:
        notes.append(
            f"⏭ Остались выключенными: <code>{result.kept_off}</code> — плагин скрыл их, "
            "потому что нет в наличии или мало баланса."
        )
    if result.logged_out:
        notes.append(
            f"🔑 FunPay не принял вход в аккаунт. Не обработано: <code>{result.paused_left}</code>. "
            "Обновите Golden Key и повторите."
        )
    elif result.paused_left:
        notes.append(
            f"⏸ FunPay попросил подождать. Не обработано: <code>{result.paused_left}</code>. "
            "Повторите через час — бот возьмёт оставшиеся лоты."
        )
    if result.cancelled:
        notes.append("⏹ Остановлено вами.")
    if notes:
        text += "\n\n" + "\n".join(notes)
    return text


async def _bulk_edit(callback: CallbackQuery, text: str, markup) -> None:
    if not isinstance(callback.message, Message):
        return
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except Exception as error:
        if "message is not modified" not in str(error).lower():
            logger.debug("bulk lots screen update skipped: %s", type(error).__name__)


async def _bulk_lots(callback: CallbackQuery, account) -> list[dict[str, Any]] | None:
    try:
        return await _get_lots_for_callback(callback, account)
    except Exception as error:
        logger.warning("bulk lots: list not loaded: %s", type(error).__name__)
        return _get_cached_lots(account.id, include_expired=True)


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:bulkstop:"))
async def handle_bulk_stop(callback: CallbackQuery, bot: Bot, state: FSMContext):
    from services import lots_bulk

    account_id = int((callback.data or "").split(":")[2])
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if account and lots_bulk.request_stop(account_id):
        await callback.answer("Останавливаю после текущего лота")
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:bulk:"))
async def handle_bulk_ask(callback: CallbackQuery, bot: Bot, state: FSMContext):
    from services import lots_bulk

    parts = (callback.data or "").split(":")
    if len(parts) < 4 or parts[3] not in lots_bulk.ACTIONS or not isinstance(callback.message, Message):
        await callback.answer()
        return
    account_id, action = int(parts[2]), parts[3]
    await state.set_state(None)
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        await callback.answer("Аккаунт не найден", show_alert=True)
        return
    if lots_bulk.is_running(account_id):
        await callback.answer("Операция с лотами уже идёт", show_alert=True)
        return
    lots = await _bulk_lots(callback, account)
    if lots is None:
        await callback.answer("Не удалось загрузить лоты. Попробуйте ещё раз.", show_alert=True)
        return
    targets, kept_off = await asyncio.to_thread(lots_bulk.plan, lots, action, account_id)
    if not targets:
        empty = {
            "off": "Включённых лотов нет",
            "on": "Нечего включать: выключенные лоты скрыты плагином из-за наличия",
            "del": "Лотов нет",
        }
        await callback.answer(empty[action], show_alert=True)
        await _show_my_lots(
            callback.model_copy(update={"data": f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:1"}), bot,
        )
        return
    count = len(targets)
    if action == "off":
        title = "🙈 <b>Деактивировать все лоты?</b>"
        body = (
            f"Будет выключено лотов: <b>{count}</b>.\n\n"
            "Лоты AutoKOSell и AutoSteamSMM останутся выключенными, пока вы не включите их снова."
        )
    elif action == "on":
        title = "👁 <b>Активировать все лоты?</b>"
        body = f"Будет включено лотов: <b>{count}</b>."
        if kept_off:
            body += (
                f"\n\nОстанутся выключенными: <b>{kept_off}</b> — плагин скрыл их, "
                "потому что нет в наличии или мало баланса."
            )
    else:
        title = "🗑 <b>Удалить все лоты?</b>"
        body = (
            f"Будет удалено лотов: <b>{count}</b>.\n\n"
            "Лоты удалятся с FunPay полностью, вернуть их будет нельзя. "
            "Привязки плагинов к этим лотам тоже удалятся."
        )
    await _bulk_edit(callback, settings_screen(title, body), LotsKeyboards.bulk_confirm(account_id, action))
    await callback.answer()


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:bulkok:"))
async def handle_bulk_run(callback: CallbackQuery, bot: Bot, state: FSMContext):
    import queue as _queue

    from services import lots_bulk

    parts = (callback.data or "").split(":")
    if len(parts) < 4 or parts[3] not in lots_bulk.ACTIONS or not isinstance(callback.message, Message):
        await callback.answer()
        return
    account_id, action = int(parts[2]), parts[3]
    account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
    if not account:
        await callback.answer("Аккаунт не найден", show_alert=True)
        return
    cancel_event = lots_bulk.claim(account_id)
    if cancel_event is None:
        await callback.answer("Операция с лотами уже идёт", show_alert=True)
        return
    try:
        lots = await _bulk_lots(callback, account)
        if lots is None:
            await callback.answer("Не удалось загрузить лоты. Попробуйте ещё раз.", show_alert=True)
            return
        try:
            fp = await asyncio.to_thread(_get_fp_account, account)
        except Exception as error:
            logger.warning("bulk lots: FunPay login failed: %s", type(error).__name__)
            await _bulk_edit(
                callback,
                settings_error("Не удалось войти в FunPay", "Проверьте Golden Key и прокси, затем повторите."),
                LotsKeyboards.lot_deleted(account_id, 1),
            )
            await callback.answer()
            return
        planned_total = len((await asyncio.to_thread(lots_bulk.plan, lots, action, account_id))[0])
        await callback.answer("Начинаю")
        progress_queue: _queue.Queue = _queue.Queue()
        task = asyncio.create_task(asyncio.to_thread(
            lots_bulk.run, fp, account_id, lots, action, cancel_event,
            lambda current: progress_queue.put(
                (current.done, current.total, current.changed, current.failed)
            ),
        ))
        shown = None
        while not task.done():
            snapshot = shown or (0, planned_total, 0, 0)
            try:
                while True:
                    snapshot = progress_queue.get_nowait()
            except _queue.Empty:
                pass
            if snapshot != shown:
                shown = snapshot
                view = lots_bulk.BulkResult(
                    action=action, done=snapshot[0], total=snapshot[1],
                    changed=snapshot[2], failed=snapshot[3],
                )
                await _bulk_edit(callback, _bulk_progress_text(view), LotsKeyboards.bulk_stop(account_id))
            await asyncio.sleep(1.5)
        result = await task
    except Exception:
        logger.exception("[%s] bulk %s failed", account_id, action)
        await _bulk_edit(
            callback,
            settings_error("Операция прервана", "Часть лотов могла измениться. Обновите список и повторите."),
            LotsKeyboards.lot_deleted(account_id, 1),
        )
        return
    finally:
        lots_bulk.release(account_id)
        _invalidate_lots_cache(account_id)
    await _bulk_edit(
        callback, _bulk_progress_text(result, finished=True), LotsKeyboards.lot_deleted(account_id, 1),
    )


@router.callback_query(F.data.startswith(f"{LotsKeyboards.PREFIX_LOTS}:"))
async def handle_my_lots(callback: CallbackQuery, bot: Bot, state: FSMContext):
    parts = callback.data.split(":")
    if (
        callback.data.count(":") == 2
        and "lot" not in parts[1]
        and "refresh" not in callback.data
        and "page_input" not in callback.data
        and "price" not in callback.data
        and "deact" not in callback.data
        and "stats" not in callback.data
        and "search" not in callback.data
    ):
        await state.set_state(None)
        await _show_my_lots(callback, bot)
    else:
        await callback.answer()


@router.message(AutoRaiseSG.waiting_lot_search)
async def handle_raise_lot_search(message: Message, bot: Bot, state: FSMContext):
    await _process_raise_lot_search(message, bot, state)


@router.message(LotSG.waiting_raise_log_date)
async def handle_raise_log_date_message(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_raise_log_date_input(message, bot, state)


@router.message(LotSG.waiting_raise_log_page)
async def handle_raise_log_page_message(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_raise_log_page_input(message, bot, state)


@router.message(LotSG.waiting_price)
async def handle_lot_price_input(message: Message, bot: Bot, state: FSMContext):
    await _process_lot_price(message, bot, state)


@router.message(LotSG.waiting_page)
async def handle_lot_page_input(message: Message, bot: Bot, state: FSMContext):
    await _process_page_input(message, bot, state)


@router.message(LotSG.waiting_search)
async def handle_lot_search_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
):
    await _process_lot_search(message, bot, state)


async def _show_lots_menu(callback: CallbackQuery, bot: Bot, force_refresh: bool = False):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return
    if not settings_account_is_available(account):
        await show_settings_account_unavailable(callback, account_id)
        await callback.answer()
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    lots_count = 0
    try:
        lots = await _get_lots_for_callback(callback, account, force_refresh=force_refresh)
        lots_count = len(lots)
    except Exception as e:
        logger.warning(f"Не удалось получить лоты для счётчика: {e}")
        stale_lots = _get_cached_lots(account_id, include_expired=True)
        lots_count = len(stale_lots or [])

    await callback.message.edit_text(
        settings_screen(s.lots_menu_title),
        reply_markup=LotsKeyboards.lots_menu(
            account_id, settings.auto_raise_enabled, lots_count, s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_raise(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return

    settings = await SettingsService.get_or_create_settings(account_id)
    today = await SettingsService.get_today_raise_count(account_id)

    next_raise = "рассчитывается" if settings.auto_raise_enabled else "—"
    try:
        from database.models import AutoRaiseCategoryState, WorkerState
        from database.session import get_session_sync
        with get_session_sync() as session:
            state = session.query(WorkerState).filter_by(account_id=account_id).first()
            category_times = [
                row.next_attempt_at
                for row in session.query(AutoRaiseCategoryState)
                .filter_by(account_id=account_id)
                .all()
                if row.next_attempt_at is not None and row.lots_count > 0
            ]
            if category_times:
                from services.timezone_defaults import account_now

                now = account_now(account_id)
                normalized_categories = [
                    target.replace(tzinfo=now.tzinfo)
                    if target.tzinfo is None
                    else target.astimezone(now.tzinfo)
                    for target in category_times
                ]
                next_real_attempt = min(normalized_categories)
                if state and state.auto_raise_rate_limit_until:
                    rate_limit_until = state.auto_raise_rate_limit_until
                    if rate_limit_until.tzinfo is None:
                        rate_limit_until = rate_limit_until.replace(tzinfo=now.tzinfo)
                    else:
                        rate_limit_until = rate_limit_until.astimezone(now.tzinfo)
                    next_real_attempt = max(next_real_attempt, rate_limit_until)
                remaining = (next_real_attempt - now).total_seconds()
                if remaining > 0:
                    if remaining >= 3600:
                        hours = remaining / 3600
                        next_raise = f"{hours:.1f} ч"
                    elif remaining >= 60:
                        minutes = int(remaining / 60)
                        next_raise = f"{minutes} мин"
                    else:
                        next_raise = f"{int(remaining)} сек"
                else:
                    next_raise = "сейчас"
    except Exception:
        pass

    text = (
        f"{s.lots_raise_title}\n\n"
        f"📤 Поднято сегодня: <code>{today}</code>\n"
        f"⏱️ Следующее через: <code>{next_raise}</code>"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.raise_menu(account_id, settings.auto_raise_enabled, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _toggle_raise(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[-1])
    await SettingsService.toggle_setting(account_id, "auto_raise_enabled")
    callback = callback.model_copy(update={'data': f"{LotsKeyboards.PREFIX_RAISE}:{account_id}"})
    await _show_raise(callback, bot)


async def _show_raise_lot_search(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    account_id = int(callback.data.split(":")[-1])
    await state.set_state(AutoRaiseSG.waiting_lot_search)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
    })
    await callback.message.edit_text(
        settings_text("📋 Настройка автоподнятия лотов\n\n"
        "Отправьте полное <code>название</code> лота\n"
        "или <code>ID</code> лота для настройки\nавтоподнятия.\n\n"
        "⬇️ Отправьте название или ID:"),
        reply_markup=LotsKeyboards.raise_lot_search(account_id, s=s),
    )
    await callback.answer()


async def _process_raise_lot_search(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    query = message.text.strip()
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        await state.clear()
        return

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await state.clear()
        if prompt_msg_id:
            await bot.edit_message_text(s.err_account_not_found, chat_id=message.chat.id, message_id=prompt_msg_id)
        else:
            await bot.send_message(user_id, s.err_account_not_found)
        return

    _, prompt_msg_id = await show_settings_message_loading(
        message,
        bot=bot,
        prompt_message_id=prompt_msg_id,
    )
    fp = await asyncio.to_thread(_get_fp_account, account)
    lots = await asyncio.to_thread(_profile_and_inactive_lots, fp, account.id)
    found = None

    url_match = re.search(r"id=(\d+)", query)
    if url_match:
        search_id = int(url_match.group(1))
        for lot in lots:
            if lot.get("lot_id") == search_id:
                found = lot
                break
    else:
        for lot in lots:
            lot_desc = lot.get("description", "")
            lot_id_str = str(lot.get("lot_id", ""))
            if query.lower() in lot_desc.lower() or query == lot_id_str:
                found = lot
                break

    await state.clear()
    if not found:
        if prompt_msg_id:
            await bot.edit_message_text(
                s.ad_lot_not_found, chat_id=message.chat.id, message_id=prompt_msg_id,
                reply_markup=LotsKeyboards.raise_lot_search(account_id, s=s),
            )
        else:
            await bot.send_message(user_id, s.ad_lot_not_found, reply_markup=LotsKeyboards.raise_lot_search(account_id, s=s))
        return

    lot_id = found["lot_id"]
    lot_name = found.get("description") or f"Лот #{lot_id}"
    config = await SettingsService.get_lot_raise_config(account_id, lot_id)
    enabled = config.enabled if config else True

    kb = LotsKeyboards.raise_lot_found(account_id, lot_id, lot_name, enabled, s=s)
    if prompt_msg_id:
        await bot.edit_message_text("📋 Найденный лот:", chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await bot.send_message(user_id, "📋 Найденный лот:", reply_markup=kb)


async def _show_raise_lot_detail(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    user_id = callback.from_user.id
    s = get_strings(user_id)

    config = await SettingsService.get_lot_raise_config(account_id, lot_id)
    enabled = config.enabled if config else True
    lot_name = config.lot_name if config else f"Лот #{lot_id}"
    status = s.btn_enabled_full if enabled else s.btn_disabled_full

    today_count = await SettingsService.get_today_raise_count(account_id)

    text = (
        f"🚀 Автоподнятие — {lot_name}\n\n"
        f"📊 Статус: <code>{status}</code>\n"
        f"📤 Поднято: <code>{today_count} за сегодня</code>"
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.raise_lot_detail(account_id, lot_id, enabled, s=s),
    )
    await callback.answer()


async def _toggle_raise_lot(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    config = await SettingsService.get_lot_raise_config(account_id, lot_id)
    lot_name = config.lot_name if config else f"Лот #{lot_id}"
    await SettingsService.toggle_lot_raise(account_id, lot_id, lot_name)
    callback = callback.model_copy(update={'data': f"{LotsKeyboards.PREFIX_RAISE}:lot:{account_id}:{lot_id}"})
    await _show_raise_lot_detail(callback, bot)


async def _get_raise_log_date_filter(
    state: FSMContext,
    account_id: int,
) -> datetime | None:
    data = await state.get_data()
    if data.get("raise_log_filter_account_id") != account_id:
        return None
    date_value = data.get("raise_log_filter_date")
    if not date_value:
        return None
    try:
        return datetime.strptime(date_value, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def _apply_raise_log_date_filter(
    query,
    date_filter: datetime | None,
    account_timezone=timezone.utc,
):
    if date_filter is None:
        return query
    start, end = local_day_bounds_utc(date_filter, account_timezone)
    return query.filter(
        RaiseLog.created_at >= start,
        RaiseLog.created_at < end,
    )


async def _show_raise_log(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return

    date_filter = await _get_raise_log_date_filter(state, account_id)
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(
            account_id=account_id
        ).first()
        account_timezone = timezone_for_settings(settings)
        count_query = session.query(func.count(RaiseLog.id)).filter(
            RaiseLog.account_id == account_id,
        )
        count_query = _apply_raise_log_date_filter(
            count_query,
            date_filter,
            account_timezone,
        )
        total = min(50, int(count_query.scalar() or 0))
        total_pages = max(1, ceil(total / RAISE_LOGS_PER_PAGE))
        page = max(1, min(page, total_pages))

        logs_query = session.query(RaiseLog).filter(
            RaiseLog.account_id == account_id
        )
        logs_query = _apply_raise_log_date_filter(
            logs_query,
            date_filter,
            account_timezone,
        )
        logs = list(
            logs_query
            .order_by(RaiseLog.created_at.desc())
            .offset((page - 1) * RAISE_LOGS_PER_PAGE)
            .limit(RAISE_LOGS_PER_PAGE)
            .all()
        )

    text = _render_raise_logs(logs, account_timezone)

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.raise_log(
            account_id,
            page,
            total_pages,
            date_filter=(
                date_filter.strftime("%d.%m.%Y")
                if date_filter
                else None
            ),
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _start_raise_log_date_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    account_id = int(parts[2])
    current_page = int(parts[3]) if len(parts) > 3 else 1
    await state.set_state(LotSG.waiting_raise_log_date)
    await state.update_data(
        raise_log_account_id=account_id,
        raise_log_current_page=current_page,
        raise_log_prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            "📜 <b>Логи автоподнятия</b>\n\n"
            "Введите дату в формате <code>ДД.ММ.ГГГГ</code>:"
        ),
        reply_markup=LotsKeyboards.raise_log_date_input_cancel(
            account_id,
            current_page,
            s=get_strings(callback.from_user.id),
        ),
    )
    await callback.answer()


async def _process_raise_log_date_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    account_id = data.get("raise_log_account_id")
    current_page = int(data.get("raise_log_current_page", 1))
    prompt_message_id = data.get("raise_log_prompt_message_id")
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    if not account_id or not prompt_message_id:
        await state.clear()
        return

    try:
        selected_date = datetime.strptime(
            (message.text or "").strip(),
            "%d.%m.%Y",
        )
    except ValueError:
        await bot.edit_message_text(
            settings_error(
                "Неверный формат даты",
                "Введите дату в формате <code>ДД.ММ.ГГГГ</code>.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=LotsKeyboards.raise_log_date_input_cancel(
                account_id,
                current_page,
                s=get_strings(message.from_user.id),
            ),
        )
        return

    await state.update_data(
        raise_log_filter_account_id=account_id,
        raise_log_filter_date=selected_date.strftime("%Y-%m-%d"),
    )
    await state.set_state(None)
    callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:1",
    )
    await _show_raise_log(callback, bot, state)


async def _reset_raise_log_date(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    account_id = int(callback.data.split(":")[2])
    await state.update_data(
        raise_log_filter_account_id=account_id,
        raise_log_filter_date=None,
    )
    callback = callback.model_copy(
        update={
            "data": f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:1"
        }
    )
    await _show_raise_log(callback, bot, state)


async def _start_raise_log_page_input(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    account_id = int(parts[2])
    total_pages = int(parts[3])
    current_page = int(parts[4])
    await state.set_state(LotSG.waiting_raise_log_page)
    await state.update_data(
        raise_log_account_id=account_id,
        raise_log_total_pages=total_pages,
        raise_log_current_page=current_page,
        raise_log_prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            "📜 <b>Логи автоподнятия</b>\n\n"
            f"Всего страниц: <code>{total_pages}</code>\n\n"
            "Введите номер страницы:"
        ),
        reply_markup=LotsKeyboards.raise_log_page_input_cancel(
            account_id,
            current_page,
            s=get_strings(callback.from_user.id),
        ),
    )
    await callback.answer()


async def _process_raise_log_page_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    account_id = data.get("raise_log_account_id")
    total_pages = int(data.get("raise_log_total_pages", 1))
    current_page = int(data.get("raise_log_current_page", 1))
    prompt_message_id = data.get("raise_log_prompt_message_id")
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
    except ValueError:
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
            reply_markup=LotsKeyboards.raise_log_page_input_cancel(
                account_id,
                current_page,
                s=get_strings(message.from_user.id),
            ),
        )
        return

    await state.set_state(None)
    callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:{page}",
    )
    await _show_raise_log(callback, bot, state)


async def _start_lot_search(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    account_id = int(parts[2])
    source_page = int(parts[3]) if len(parts) > 3 else 1
    s = get_strings(callback.from_user.id)
    await state.set_state(LotSG.waiting_search)
    await state.update_data(
        lot_search_account_id=account_id,
        lot_search_source_page=source_page,
        lot_search_prompt_message_id=callback.message.message_id,
    )
    await callback.message.edit_text(
        settings_text(
            "🔍 <b>Поиск лотов</b>\n\n"
            "Введите <code>ID</code>, полную <code>ссылку FunPay</code> или часть "
            "<code>названия лота</code>."
        ),
        reply_markup=LotsKeyboards.lot_search_input_cancel(
            account_id,
            source_page,
            s=s,
        ),
    )
    await callback.answer()


async def _show_lot_search_results(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    account_id = int(parts[2])
    requested_page = int(parts[3]) if len(parts) > 3 else 1
    data = await state.get_data()
    source_page = int(data.get("lot_search_source_page", 1))
    query = str(data.get("lot_search_query") or "")
    matches = (
        data.get("lot_search_results")
        if data.get("lot_search_account_id") == account_id
        else None
    )
    if not isinstance(matches, list):
        matches = []

    per_page = 10
    total_pages = max(1, ceil(len(matches) / per_page))
    page = max(1, min(requested_page, total_pages))
    page_lots = matches[(page - 1) * per_page:page * per_page]
    if matches:
        text = (
            "🔍 <b>Результаты поиска</b>\n\n"
            f"Запрос: <code>{escape(query)}</code>\n"
            f"Найдено: <code>{len(matches)}</code>"
        )
    else:
        text = (
            "🔍 <b>Результаты поиска</b>\n\n"
            f"Запрос: <code>{escape(query)}</code>\n"
            "Ничего не найдено."
        )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.lot_search_results(
            account_id,
            page_lots,
            page,
            total_pages,
            source_page,
            s=get_strings(callback.from_user.id),
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _process_lot_search(
    message: Message,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    account_id = data.get("lot_search_account_id")
    source_page = int(data.get("lot_search_source_page", 1))
    prompt_message_id = data.get("lot_search_prompt_message_id")
    query = (message.text or "").strip()
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not prompt_message_id:
        await state.clear()
        return

    s = get_strings(message.from_user.id)
    if not query:
        await bot.edit_message_text(
            settings_error(
                "Пустой запрос",
                "Введите <code>ID</code>, <code>ссылку FunPay</code> или часть "
                "<code>названия лота</code>.",
            ),
            chat_id=message.chat.id,
            message_id=prompt_message_id,
            reply_markup=LotsKeyboards.lot_search_input_cancel(
                account_id,
                source_page,
                s=s,
            ),
        )
        return

    account = await AccountService.get_account_by_id(
        account_id,
        message.from_user.id,
    )
    if not account:
        await state.clear()
        return

    lots = _get_cached_lots(account_id)
    if lots is None:
        _, prompt_message_id = await show_settings_message_loading(
            message,
            bot=bot,
            prompt_message_id=prompt_message_id,
        )
        try:
            lots = await asyncio.to_thread(_fetch_lots, account)
        except Exception:
            logger.exception("settings lot search fetch failed")
            lots = _get_cached_lots(account_id, include_expired=True)
            if lots is None:
                await bot.edit_message_text(
                    settings_error(
                        "Не удалось загрузить лоты",
                        "Попробуйте повторить поиск позже.",
                    ),
                    chat_id=message.chat.id,
                    message_id=prompt_message_id,
                    reply_markup=LotsKeyboards.lot_search_input_cancel(
                        account_id,
                        source_page,
                        s=s,
                    ),
                )
                return

    matches = _match_lots(lots, query)
    await state.update_data(
        lot_search_account_id=account_id,
        lot_search_source_page=source_page,
        lot_search_query=query,
        lot_search_results=matches,
        lot_search_prompt_message_id=prompt_message_id,
    )
    await state.set_state(None)
    callback = _SyntheticSettingsCallback(
        bot=bot,
        message=message,
        message_id=prompt_message_id,
        data=f"{LotsKeyboards.PREFIX_LOTS}:search_page:{account_id}:1",
    )
    await _show_lot_search_results(callback, bot, state)


async def _show_my_lots(
    callback: CallbackQuery,
    bot: Bot,
    *,
    force_refresh: bool = False,
):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[1])
    page = int(parts[2])

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return

    try:
        lots = await _get_lots_for_callback(
            callback,
            account,
            force_refresh=force_refresh,
        )
    except Exception as exc:
        logger.warning("Не удалось обновить список лотов: %s", exc)
        lots = _get_cached_lots(account_id, include_expired=True)
        if lots is None:
            await callback.message.edit_text(
                settings_error("Не удалось загрузить лоты", "FunPay не ответил. Попробуйте ещё раз через минуту."),
                reply_markup=LotsKeyboards.my_lots(account_id, [], 1, 1, s=s),
                parse_mode="HTML",
            )
            return

    per_page = 10
    total_pages = max(1, (len(lots) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    page_lots = lots[(page - 1) * per_page: page * per_page]

    if not lots:
        text = "📋 Мои лоты\n\nНет лотов на FunPay."
    else:
        text = "📋 Мои лоты"

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.my_lots(
            account_id, page_lots, page, total_pages, s=s, bulk=_bulk_info(lots),
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _refresh_lots(callback: CallbackQuery, bot: Bot):
    account_id = int(callback.data.split(":")[-1])
    callback = callback.model_copy(update={'data': f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:1"})
    await _show_my_lots(callback, bot, force_refresh=True)


async def _show_lot_detail(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return

    try:
        lots = await _get_lots_for_callback(callback, account)
    except Exception as exc:
        logger.warning("Не удалось загрузить лоты: %s", exc)
        lots = _get_cached_lots(account_id, include_expired=True) or []
    lot = None
    for l in lots:
        if l.get("lot_id") == lot_id:
            lot = l
            break

    if not lot:
        try:
            await show_settings_loading(callback)
            fp = await asyncio.to_thread(_get_fp_account, account)
            lot = await asyncio.to_thread(fp.get_lot_info, lot_id)
        except Exception:
            pass

    if not lot:
        await callback.message.edit_text(
            settings_error("Лот не найден", "FunPay не ответил или лот удалён. Обновите список лотов."),
            reply_markup=LotsKeyboards.lot_deleted(account_id, page),
        )
        await callback.answer()
        return

    lot_name = lot.get("description") or lot.get("name") or "—"
    raw_price = lot.get("price", 0)
    lot_currency = lot.get("currency", "₽")
    price = _format_price(round(float(raw_price), 2), lot_currency) if raw_price else "—"
    is_active = lot.get("active", True)

    delivery_count = await SettingsService.get_products_count(account_id, lot_id)

    with get_session_sync() as session:
        sales_count = session.query(func.count(DeliveryLog.id)).filter(
            DeliveryLog.account_id == account_id,
            (DeliveryLog.lot_id == lot_id) | (DeliveryLog.lot_name == lot_name),
            DeliveryLog.status == "success",
        ).scalar() or 0

        revenue_sum = session.query(func.coalesce(func.sum(DeliveryLog.amount), 0)).filter(
            DeliveryLog.account_id == account_id,
            (DeliveryLog.lot_id == lot_id) | (DeliveryLog.lot_name == lot_name),
            DeliveryLog.status == "success",
        ).scalar() or 0

    text = _render_lot_detail_text(
        lot_id=lot_id,
        lot_name=lot_name,
        price=price,
        delivery_count=delivery_count,
        sales_count=sales_count,
        sales_sum=revenue_sum,
        currency=lot_currency,
    )

    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.lot_detail(account_id, lot_id, is_active, page, s=s),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _show_lot_statistics(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        await callback.answer(s.acc_not_found, show_alert=True)
        return

    try:
        lots = await _get_lots_for_callback(callback, account)
    except Exception as exc:
        logger.warning("Не удалось загрузить лот для статистики: %s", exc)
        lots = _get_cached_lots(account_id, include_expired=True) or []
    lot = next((item for item in lots if item.get("lot_id") == lot_id), None)
    if not lot:
        await callback.message.edit_text(
            settings_error("Лот не найден", "FunPay не ответил или лот удалён. Обновите список лотов."),
            reply_markup=LotsKeyboards.lot_deleted(account_id, page),
        )
        await callback.answer()
        return

    lot_name = lot.get("description") or lot.get("name") or "—"
    lot_currency = lot.get("currency", "₽")
    await show_settings_loading(callback)
    statistics = _get_lot_statistics(account_id, lot_id, lot_name)
    text = _render_lot_statistics(
        lot_id=lot_id,
        lot_name=lot_name,
        currency=lot_currency,
        statistics=statistics,
    )
    await callback.message.edit_text(
        settings_text(text),
        reply_markup=LotsKeyboards.lot_statistics(
            account_id,
            lot_id,
            page,
            s=s,
        ),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await callback.answer()


async def _start_change_price(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1

    lot_currency = "₽"
    account = await AccountService.get_account_by_id(account_id, user_id)
    if account:
        try:
            lots = await _get_lots_for_callback(callback, account)
        except Exception:
            lots = _get_cached_lots(account_id, include_expired=True) or []
        for lot in lots:
            if lot.get("lot_id") == lot_id:
                lot_currency = lot.get("currency", "₽")
                break

    await state.set_state(LotSG.waiting_price)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_LOT_ID: lot_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
        "lot_currency": lot_currency,
        "lot_page": page,
    })
    await callback.message.edit_text(
        settings_text("💲 Изменение цены\n\nСколько хотите получать за продажу? Комиссию FunPay добавит сверху.\n\nВведите новую цену:"),
        reply_markup=LotsKeyboards.price_input_cancel(
            account_id,
            lot_id,
            page,
            s=s,
        ),
    )
    await callback.answer()


async def _process_lot_price(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    lot_id = data.get(StateData.SETTINGS_LOT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    page = int(data.get("lot_page", 1))

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id or not lot_id:
        await state.clear()
        return

    new_price, price_error = validate_text("price", message.text or "")
    if price_error:
        err_text = "❌ Введите корректную цену (число > 0)."
        err_kb = LotsKeyboards.price_input_cancel(
            account_id,
            lot_id,
            page,
            s=s,
        )
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await bot.send_message(user_id, err_text)
        return

    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_LOT_ID: lot_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: prompt_msg_id,
        "new_price": new_price,
        "lot_currency": data.get("lot_currency", "₽"),
        "lot_page": page,
    })

    text = (
        f"⚠️ Подтверждение изменения цены\n\n"
        f"💲 Станет: <code>{new_price} {data.get('lot_currency', '₽')}</code>\n\n"
        f"Это ваша цена. Для покупателя она будет выше на комиссию FunPay."
    )
    kb = LotsKeyboards.price_confirm(account_id, lot_id, page, s=s)
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb)
    else:
        await bot.send_message(user_id, text, reply_markup=kb)


async def _confirm_price(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    data = await state.get_data()
    page = int(parts[4]) if len(parts) > 4 else int(data.get("lot_page", 1))
    new_price = data.get("new_price")
    lot_currency = data.get("lot_currency", "₽")
    search_data = (
        {
            key: value
            for key, value in data.items()
            if key.startswith("lot_search_")
        }
        if page < 0
        else {}
    )
    await state.clear()
    if search_data:
        await state.update_data(**search_data)

    if not new_price:
        await callback.answer("❌ Ошибка: начните заново", show_alert=True)
        return

    await show_settings_loading(callback)
    try:
        from services.encryption_service import get_encryption_service
        from services.account_service import AccountService
        from funpay_api.account import Account as FPAccount, parse_proxy
        encryption = get_encryption_service()
        account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
        if account:
            golden_key = encryption.decrypt(account.golden_key_encrypted)
            proxy = None
            if account.proxy_encrypted:
                proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
            fp = FPAccount(golden_key=golden_key, proxy=proxy)

            def _update_price() -> None:
                fp.get()
                fp.update_lot_price(lot_id, new_price)

            await asyncio.to_thread(_update_price)
        _invalidate_lots_cache(account_id)
    except Exception:
        logger.exception("settings lot action failed")
        await callback.message.edit_text(
            settings_error("Цена не изменена", "FunPay не ответил. Попробуйте ещё раз через минуту."),
            reply_markup=LotsKeyboards.price_result(account_id, lot_id, page, s=s),
        )
        await callback.answer()
        return

    await callback.message.edit_text(
        settings_text(f"✅ Цена изменена!\n\n"
        f"💲 Новая цена: <code>{new_price} {lot_currency}</code>\n\nЦена обновлена на FunPay."),
        reply_markup=LotsKeyboards.price_result(
            account_id,
            lot_id,
            page,
            s=s,
        ),
    )
    await callback.answer()


async def _deactivate_lot(callback: CallbackQuery, bot: Bot):
    parts = callback.data.split(":")
    account_id = int(parts[2])
    lot_id = int(parts[3])
    page = int(parts[4]) if len(parts) > 4 else 1
    target_active = (
        bool(int(parts[5]))
        if len(parts) > 5 and parts[5] in {"0", "1"}
        else None
    )

    await show_settings_loading(callback)
    try:
        from services.encryption_service import get_encryption_service
        from services.account_service import AccountService
        from funpay_api.account import Account as FPAccount, parse_proxy
        encryption = get_encryption_service()
        account = await AccountService.get_account_by_id(account_id, callback.from_user.id)
        if not account:
            raise RuntimeError("Аккаунт не найден")
        golden_key = encryption.decrypt(account.golden_key_encrypted)
        proxy = None
        if account.proxy_encrypted:
            proxy = parse_proxy(encryption.decrypt(account.proxy_encrypted))
        fp = FPAccount(golden_key=golden_key, proxy=proxy)

        def _change_lot_state(requested_state):
            fp.get()
            resolved_state = requested_state
            if resolved_state is None:
                lot_info = fp.get_lot_info(lot_id)
                current_active = (
                    bool(lot_info.get("active", True))
                    if lot_info
                    else True
                )
                resolved_state = not current_active
            fp.set_lot_active(lot_id, resolved_state)
            return resolved_state

        target_active = await asyncio.to_thread(
            _change_lot_state,
            target_active,
        )

        cached_lots = _get_cached_lots(account_id, include_expired=True)
        if cached_lots is not None:
            for lot in cached_lots:
                try:
                    cached_lot_id = int(lot.get("lot_id", 0))
                except (TypeError, ValueError):
                    continue
                if cached_lot_id == lot_id:
                    lot["active"] = target_active
                    from services import lots_inventory

                    lots_inventory.set_lot_active(account_id, lot, bool(target_active))
                    break
            _store_lots_cache(account_id, cached_lots)
        else:
            _invalidate_lots_cache(account_id)
    except Exception:
        logger.exception("settings lot action failed")
        await callback.message.edit_text(
            settings_error("Лот не изменён", "FunPay не ответил. Попробуйте ещё раз через минуту."),
            reply_markup=LotsKeyboards.price_result(account_id, lot_id, page, s=get_strings(callback.from_user.id)),
        )
        await callback.answer()
        return

    callback = callback.model_copy(
        update={
            "data": (
                f"{LotsKeyboards.PREFIX_LOTS}:lot:"
                f"{account_id}:{lot_id}:{page}"
            )
        }
    )
    await _show_lot_detail(callback, bot)


async def _start_page_input(callback: CallbackQuery, bot: Bot, state: FSMContext):
    user_id = callback.from_user.id
    s = get_strings(user_id)
    parts = callback.data.split(":")
    account_id = int(parts[2])
    total_pages = int(parts[3])
    await state.set_state(LotSG.waiting_page)
    await state.update_data({
        StateData.SETTINGS_ACCOUNT_ID: account_id,
        StateData.SETTINGS_PROMPT_MESSAGE_ID: callback.message.message_id,
        "total_pages": total_pages,
    })
    await callback.message.edit_text(
        settings_text(f"📄 Переход к странице\n\n"
        f"Всего страниц: <code>{total_pages}</code>\n\n"
        f"Введите номер страницы.\n\n⬇️ Отправьте число:"),
        reply_markup=LotsKeyboards.page_input_cancel(account_id, s=s),
    )
    await callback.answer()


async def _process_page_input(message: Message, bot: Bot, state: FSMContext):
    user_id = message.from_user.id
    s = get_strings(user_id)
    data = await state.get_data()
    account_id = data.get(StateData.SETTINGS_ACCOUNT_ID)
    prompt_msg_id = data.get(StateData.SETTINGS_PROMPT_MESSAGE_ID)
    total_pages = data.get("total_pages", 1)

    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if not account_id:
        await state.clear()
        return

    try:
        page = int(message.text.strip())
        if page < 1 or page > total_pages:
            raise ValueError
    except ValueError:
        err_text = f"❌ Введите число от 1 до {total_pages}."
        err_kb = LotsKeyboards.page_input_cancel(account_id, s=s)
        if prompt_msg_id:
            await bot.edit_message_text(err_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=err_kb)
        else:
            await bot.send_message(user_id, err_text)
        return

    await state.clear()

    account = await AccountService.get_account_by_id(account_id, user_id)
    if not account:
        return

    lots = _get_cached_lots(account_id)
    if lots is None:
        _, prompt_msg_id = await show_settings_message_loading(
            message,
            bot=bot,
            prompt_message_id=prompt_msg_id,
        )
        lots = await asyncio.to_thread(_fetch_lots, account)

    per_page = 10
    total_pages_real = max(1, (len(lots) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages_real))
    page_lots = lots[(page - 1) * per_page: page * per_page]

    if not lots:
        text = "📋 Мои лоты\n\nНет лотов на FunPay."
    else:
        text = "📋 Мои лоты"

    kb = LotsKeyboards.my_lots(
        account_id, page_lots, page, total_pages_real, s=s, bulk=_bulk_info(lots),
    )
    if prompt_msg_id:
        await bot.edit_message_text(settings_text(text), chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    else:
        await bot.send_message(
            message.chat.id, text, reply_markup=kb,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
