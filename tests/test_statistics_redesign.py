from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from database.models import AccountStatus
from funpay_api.account import Account
from services import statistics_service as statistics_service_module
from services.account_service import AccountService
from services.statistics_service import StatisticsService
from telegram.handlers import statistics as statistics_handler
from telegram.keyboards.statistics_keyboards import StatisticsKeyboards


@pytest.fixture(autouse=True)
def _single_account_statistics(monkeypatch):
    monkeypatch.setattr(
        statistics_handler,
        "_has_multiple_accounts",
        AsyncMock(return_value=False),
    )


def _account(account_id: int = 7, status=AccountStatus.ACTIVE):
    return SimpleNamespace(
        id=account_id,
        username="seller<one>",
        funpay_user_id=12345,
        status=status,
    )


def _callback(data: str, callback_id: str = "callback"):
    return SimpleNamespace(
        id=callback_id,
        data=data,
        from_user=SimpleNamespace(id=100, username="owner"),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=100),
            message_id=77,
            edit_text=AsyncMock(),
        ),
        answer=AsyncMock(),
    )


def _bot():
    return SimpleNamespace(
        edit_message_text=AsyncMock(),
        send_message=AsyncMock(),
        delete_message=AsyncMock(),
    )


def _period(counts=(2, 7, 20, 80), sums=(250, 900, 2800, 12000)):
    return {
        "day": counts[0],
        "week": counts[1],
        "month": counts[2],
        "all": counts[3],
        "day_sum": sums[0],
        "week_sum": sums[1],
        "month_sum": sums[2],
        "all_sum": sums[3],
    }


def _account_stats():
    return {
        "success": True,
        "user_id": 12345,
        "username": "seller<one>",
        "balance": 1540.5,
        "currency": "₽",
        "rating": 4.98,
        "reviews_count": 274,
        "active_orders_count": 2,
        "active_orders": [{"price": 300}, {"price": 450.5}],
        "available_funds": {"hour": 300, "day": 250, "2day": 200.5},
        "sales_stats": _period(),
        "refund_stats": _period((0, 1, 2, 5), (0, 100, 250, 600)),
        "conversion": {"day": 100, "week": 88, "month": 91, "all": 94},
        "updated_at": datetime(2026, 7, 21, 12, 30, 5),
    }


def _order(order_id: str, status: str = "paid"):
    return {
        "order_id": order_id,
        "description": "Resident Evil Village",
        "lot_name": "Resident <Evil>",
        "buyer": "buyer<&>",
        "buyer_id": 54321,
        "price": 399.5,
        "currency": "₽",
        "date": "21.07.2026",
        "time": "12:15",
        "status": status,
        "url": f"https://funpay.com/orders/{order_id}/",
        "lot_url": "https://funpay.com/lots/offer?id=1",
    }


def _lot():
    return {
        "description": "ELDEN <RING>",
        "url": "https://funpay.com/lots/offer?id=1",
        "sales_day": 3,
        "sales_week": 12,
        "sales_month": 42,
        "sales_all": 180,
        "revenue_day": 450,
        "revenue_week": 1800,
        "revenue_month": 6400,
        "revenue_all": 27000,
        "refunds_day": 0,
        "refunds_week": 1,
        "refunds_month": 2,
        "refunds_all": 4,
        "refunds_sum_day": 0,
        "refunds_sum_week": 150,
        "refunds_sum_month": 300,
        "refunds_sum_all": 600,
    }


def test_combined_funpay_date_is_split_into_real_date_and_time():
    assert statistics_handler._split_date_time("18 августа 14:36") == (
        "18 августа", "14:36",
    )
    assert statistics_handler._split_date_time("18 августа, 14:36") == (
        "18 августа", "14:36",
    )


def test_account_statistics_card_uses_complete_new_design():
    text = statistics_handler._account_stats_text(_account(), _account_stats())

    assert text.startswith(
        "📊 <b>Статистика</b>\n"
        + statistics_handler._separator("Статистика")
    )
    assert "seller&lt;one&gt;" in text
    assert "💰 <b>Финансы</b>" in text
    assert "✅ <b>Продажи</b>" in text
    assert "↩️ <b>Возвраты</b>" in text
    assert "📈 <b>Успешные сделки</b>" not in text
    assert "Сегодня: <code>2 (250 ₽)</code>" in text
    assert statistics_handler._separator("Обновлено") in text
    assert "%" not in text


def test_main_account_card_always_keeps_account_name():
    text = statistics_handler._account_stats_text(_account(), _account_stats())

    assert "👤 Аккаунт:" in text
    assert "seller&lt;one&gt;" in text


@pytest.mark.asyncio
async def test_nested_single_account_context_is_hidden():
    text = await statistics_handler._account_context_line(100, "seller", 12345)

    assert text == ""


@pytest.mark.asyncio
async def test_multiple_accounts_keep_account_context(monkeypatch):
    monkeypatch.setattr(
        statistics_handler,
        "_has_multiple_accounts",
        AsyncMock(return_value=True),
    )

    text = await statistics_handler._account_context_line(100, "seller<one>", 12345)

    assert "👤 Аккаунт:" in text
    assert "seller&lt;one&gt;" in text


def test_separator_is_only_slightly_longer_than_heading():
    assert len(statistics_handler._separator("Лот")) == 5
    assert len(statistics_handler._separator("Статистика")) == 10
    assert len(statistics_handler._separator("Активные заказы")) == 13


def test_zero_operations_use_compact_count_and_amount_format():
    assert statistics_handler._stat_line("Сегодня", 0, 0, "₽") == (
        "Сегодня: <code>0 (0 ₽)</code>"
    )


def test_statistics_main_keyboard_is_compact_and_colored():
    markup = StatisticsKeyboards.account_stats(7, active_orders_count=2)

    assert [len(row) for row in markup.inline_keyboard] == [1, 2, 2]
    assert markup.inline_keyboard[0][0].style == "primary"
    assert [button.text for button in markup.inline_keyboard[1]] == [
        "📦 Активные заказы (2)", "🏷 Статистика лотов",
    ]
    assert [button.style for button in markup.inline_keyboard[1]] == [
        "primary", "primary",
    ]
    assert [button.text for button in markup.inline_keyboard[2]] == [
        "↩️ Возвраты", "✅ Продажи",
    ]
    assert [button.style for button in markup.inline_keyboard[2]] == [
        "danger", "success",
    ]
    assert "(2)" in markup.inline_keyboard[1][0].text
    assert all(
        button.text != "‹ Назад"
        for row in markup.inline_keyboard
        for button in row
    )


def test_account_selection_uses_button_color_without_status_emoji():
    accounts = [
        _account(1, AccountStatus.ACTIVE),
        _account(2, AccountStatus.ERROR),
        _account(3, AccountStatus.PAUSED),
    ]
    accounts[0].username = "active"
    accounts[1].username = "error"
    accounts[2].username = "paused"

    markup = StatisticsKeyboards.account_select(accounts)

    assert [row[0].text for row in markup.inline_keyboard[:3]] == ["active", "error", "paused"]
    assert [row[0].style for row in markup.inline_keyboard[:3]] == ["success", "danger", "primary"]


def test_active_orders_keyboard_has_mobile_pagination_and_colors():
    orders = [_order(f"A{i}") for i in range(1, 7)]
    markup = StatisticsKeyboards.active_orders(7, orders, page=1, total_pages=3)

    assert all(row[0].style == "primary" for row in markup.inline_keyboard[:6])
    navigation = markup.inline_keyboard[6]
    assert [button.text for button in navigation] == ["◀️", "1 / 3", "▶️"]
    assert navigation[0].callback_data == StatisticsKeyboards.NOOP
    assert navigation[0].style is None
    assert navigation[2].style == "primary"


def test_all_statistics_lists_paginate_ten_items_and_keep_edge_arrows():
    orders = [_order(f"A{i}") for i in range(1, 16)]
    lots = [dict(_lot(), description=f"Game {i}") for i in range(1, 16)]

    active_first = StatisticsKeyboards.active_orders(7, orders[:10], 1, 2)
    active_second = StatisticsKeyboards.active_orders(7, orders[10:], 2, 2)
    sales = StatisticsKeyboards.recent_sales(7, orders[:10], 1, 2)
    refunds = StatisticsKeyboards.recent_refunds(7, orders[:10], 1, 2)
    lot_page = StatisticsKeyboards.lot_stats(7, lots[10:], "sales", 2, 2, 10)

    assert len(active_first.inline_keyboard[:10]) == 10
    assert [button.text for button in active_first.inline_keyboard[10]] == [
        "◀️", "1 / 2", "▶️",
    ]
    assert active_first.inline_keyboard[10][0].style is None
    assert active_first.inline_keyboard[10][1].style is None
    assert active_second.inline_keyboard[5][2].style is None
    assert all(row[0].style == "success" for row in sales.inline_keyboard[:10])
    assert all("✅" not in row[0].text for row in sales.inline_keyboard[:10])
    assert all("↩️" not in row[0].text for row in refunds.inline_keyboard[:10])
    assert all(row[0].style == "danger" for row in refunds.inline_keyboard[:10])
    assert lot_page.inline_keyboard[0][0].text == "Game 11"
    assert lot_page.inline_keyboard[5][1].callback_data == (
        f"{StatisticsKeyboards.LIST_PAGE_INPUT}:lots:7:2:2"
    )


def test_lot_ranking_uses_medals_only_for_first_three_places():
    lots = [dict(_lot(), description=f"Game {i}") for i in range(1, 6)]
    markup = StatisticsKeyboards.lot_stats(7, lots)

    assert [row[0].text for row in markup.inline_keyboard[:5]] == [
        "🥇 Game 1",
        "🥈 Game 2",
        "🥉 Game 3",
        "Game 4",
        "Game 5",
    ]
    assert markup.inline_keyboard[7][0].text == "🔄 Обновить"
    assert markup.inline_keyboard[7][0].callback_data == (
        f"{StatisticsKeyboards.LOT_STATS}:7"
    )


def test_detail_back_buttons_preserve_source_page():
    assert StatisticsKeyboards.order_detail_back(
        7, "sales", 2,
    ).inline_keyboard[0][0].callback_data == f"{StatisticsKeyboards.RECENT_SALES}:7:2"
    assert StatisticsKeyboards.order_detail_back(
        7, "refunds", 3,
    ).inline_keyboard[0][0].callback_data == f"{StatisticsKeyboards.RECENT_REFUNDS}:7:3"
    assert StatisticsKeyboards.lot_detail(
        7, 2,
    ).inline_keyboard[0][0].callback_data == f"{StatisticsKeyboards.BACK_LOTS}:7:2"


def test_all_statistics_submenus_return_to_cached_account_card():
    order = _order("A1")
    lot = _lot()
    keyboards = [
        StatisticsKeyboards.active_orders(7, [order]),
        StatisticsKeyboards.recent_sales(7, [order]),
        StatisticsKeyboards.recent_refunds(7, [order]),
        StatisticsKeyboards.lot_stats(7, [lot]),
    ]

    assert all(
        markup.inline_keyboard[-1][0].callback_data
        == f"{StatisticsKeyboards.BACK_ACCOUNT}:7"
        for markup in keyboards
    )


def test_lot_sort_uses_color_instead_of_checkmark():
    markup = StatisticsKeyboards.lot_stats(7, [_lot()], sort_by="revenue")
    sort_row = markup.inline_keyboard[2]

    assert [button.style for button in sort_row] == ["primary", "success", "primary"]
    assert all("✓" not in button.text for button in sort_row)


@pytest.mark.asyncio
async def test_active_orders_populated_and_empty_states(monkeypatch):
    account = _account()
    monkeypatch.setattr(statistics_handler, "_get_account_by_callback", AsyncMock(return_value=account))
    bot = _bot()

    monkeypatch.setattr(
        StatisticsService,
        "get_active_orders",
        lambda _account: {
            "success": True,
            "orders": [_order("A1"), _order("A2")],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    await statistics_handler._show_active_orders(
        _callback(f"{StatisticsKeyboards.ACTIVE_ORDERS}:7"),
        bot,
    )
    loading = bot.edit_message_text.await_args_list[0].args[0]
    assert loading == "📦 <b>Активные заказы</b>\n⏳ Загружаем активные заказы…"
    populated = bot.edit_message_text.await_args_list[-1].args[0]
    assert "📋 Всего: <code>2</code>" in populated
    assert "Выберите заказ" not in populated

    monkeypatch.setattr(
        StatisticsService,
        "get_active_orders",
        lambda _account: {
            "success": True,
            "orders": [],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    await statistics_handler._show_active_orders(
        _callback(f"{StatisticsKeyboards.ACTIVE_ORDERS}:7"),
        bot,
    )
    empty = bot.edit_message_text.await_args_list[-1].args[0]
    assert "Активных заказов пока нет." in empty
    assert statistics_handler._separator("Активные заказы") in empty


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "callback_prefix", "payload_key", "heading"),
    [
        ("get_recent_sales", StatisticsKeyboards.RECENT_SALES, "sales", "✅ <b>Продажи</b>"),
        ("get_recent_refunds", StatisticsKeyboards.RECENT_REFUNDS, "refunds", "↩️ <b>Возвраты</b>"),
    ],
)
async def test_recent_operations_populated_design(
    monkeypatch,
    method_name,
    callback_prefix,
    payload_key,
    heading,
):
    account = _account()
    monkeypatch.setattr(statistics_handler, "_get_account_by_callback", AsyncMock(return_value=account))
    monkeypatch.setattr(
        StatisticsService,
        method_name,
        lambda _account: {
            "success": True,
            payload_key: [_order("A1", "closed")],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    bot = _bot()
    callback = _callback(f"{callback_prefix}:7")

    if payload_key == "sales":
        await statistics_handler._show_recent_sales(callback, bot)
    else:
        await statistics_handler._show_recent_refunds(callback, bot)

    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert heading in text
    assert "Показано" not in text
    assert statistics_handler._separator(
        "Продажи" if payload_key == "sales" else "Возвраты"
    ) in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "heading", "status_text"),
    [
        ("paid", "📦 <b>Заказ</b>", "Ожидает подтверждения"),
        ("closed", "✅ <b>Продажа</b>", "Завершён"),
        ("refunded", "↩️ <b>Возврат</b>", "Возвращён"),
    ],
)
async def test_order_detail_design_for_every_status(monkeypatch, status, heading, status_text):
    account = _account()
    monkeypatch.setattr(AccountService, "get_account_by_id", AsyncMock(return_value=account))
    monkeypatch.setattr(
        StatisticsService,
        "get_order_detail",
        lambda _account, order_id: {
            "success": True,
            "order": _order(order_id, status),
        },
    )
    bot = _bot()

    await statistics_handler._show_order_detail(
        _callback(f"{StatisticsKeyboards.ORDER_DETAIL}:7:A1:1"),
        bot,
    )

    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert heading in text
    assert statistics_handler._separator(
        {"paid": "Заказ", "closed": "Продажа", "refunded": "Возврат"}[status]
    ) in text
    assert statistics_handler._separator("Статус") in text
    assert "Resident &lt;Evil&gt;" in text
    assert "buyer&lt;&amp;&gt;" in text
    assert status_text in text
    assert "🏷 Лот: <code>Resident &lt;Evil&gt;</code>" in text
    assert 'href="https://funpay.com/lots/offer?id=1"' not in text
    assert 'href="https://funpay.com/orders/A1/"' in text
    assert 'href="https://funpay.com/users/54321/"' in text
    assert "🆔 Заказ:" in text
    assert "📌 Статус:" in text
    keyboard = bot.edit_message_text.await_args_list[-1].kwargs["reply_markup"]
    assert [button.text for button in keyboard.inline_keyboard[0]] == [
        "📦 Заказ",
        "✏️ Написать",
    ]
    assert keyboard.inline_keyboard[0][0].url == (
        "https://funpay.com/orders/A1/"
    )
    assert keyboard.inline_keyboard[0][1].callback_data == "ntf_write:7:A1"
    assert keyboard.inline_keyboard[1][0].text == "📋 Заготовки"
    assert keyboard.inline_keyboard[1][0].callback_data == "ntf_templates:7:A1"


@pytest.mark.asyncio
async def test_lot_list_and_detail_have_populated_test_state(monkeypatch):
    account = _account()
    lot = _lot()
    monkeypatch.setattr(statistics_handler, "_get_account_by_callback", AsyncMock(return_value=account))
    monkeypatch.setattr(
        StatisticsService,
        "get_lot_stats",
        lambda _account: {
            "success": True,
            "lots": [lot],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    bot = _bot()

    await statistics_handler._show_lot_stats(
        _callback(f"{StatisticsKeyboards.LOT_STATS}:7"),
        bot,
    )
    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    list_text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "🏷 <b>Статистика</b>" in list_text
    assert "Лотов:" not in list_text

    await statistics_handler._show_lot_detail(
        _callback(f"{StatisticsKeyboards.LOT_DETAIL}:7:0"),
        bot,
    )
    detail_text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "ELDEN &lt;RING&gt;" in detail_text
    assert "🎮 Название:" in detail_text
    assert "🎮 Название: <code>ELDEN &lt;RING&gt;</code>" in detail_text
    assert 'href="https://funpay.com/lots/offer?id=1"' not in detail_text
    assert statistics_handler._separator("Лот") in detail_text
    assert statistics_handler._separator("Продажи") in detail_text
    assert statistics_handler._separator("Возвраты") in detail_text
    assert (
        "За всё время: <code>180 (27 000 ₽)</code>"
        in detail_text
    )


def test_combined_statistics_has_accounts_totals_and_month_share():
    accounts = [_account(7), _account(8)]
    combined = {
        "currency": "₽",
        "total_balance": 4200,
        "total_active_orders": 3,
        "sales_stats": _period((5, 20, 50, 200), (700, 2800, 8000, 32000)),
        "refund_stats": _period((0, 1, 3, 7), (0, 120, 450, 1000)),
        "conversion": {"day": 100, "week": 95, "month": 94, "all": 97},
        "updated_at": datetime(2026, 7, 21, 12, 45, 0),
        "per_account": [
            {
                "success": True,
                "username": "first<shop>",
                "user_id": 111,
                "sales_month": 30,
                "revenue_month": 5000,
            },
            {
                "success": True,
                "username": "second",
                "user_id": 222,
                "sales_month": 20,
                "revenue_month": 3000,
            },
        ],
    }

    text = statistics_handler._combined_stats_text(accounts, combined)

    assert text.startswith(
        "📊 <b>Общая статистика</b>\n"
        + statistics_handler._separator("Общая статистика")
    )
    assert "first&lt;shop&gt;" in text
    assert "💰 Баланс: <code>4 200 ₽</code>" in text
    assert "📊 <b>Доля за месяц</b>" in text
    assert "██████░░░░" in text
    assert "Успешные сделки" not in text
    assert statistics_handler._separator("Обновлено") in text


@pytest.mark.asyncio
async def test_statistics_network_call_runs_in_background(monkeypatch):
    to_thread = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(statistics_handler.asyncio, "to_thread", to_thread)

    result = await statistics_handler._run_statistics_call(lambda: None, "argument")

    assert result == {"success": True}
    to_thread.assert_awaited_once()


@pytest.mark.asyncio
async def test_opening_statistics_does_not_block_first_manual_refresh(monkeypatch):
    account = _account()
    set_cooldown = MagicMock()
    monkeypatch.setattr(statistics_handler, "_set_cooldown", set_cooldown)
    monkeypatch.setattr(
        StatisticsService,
        "get_account_stats",
        lambda _account: _account_stats(),
    )
    bot = _bot()

    await statistics_handler._load_and_show_stats(
        100,
        100,
        account,
        bot,
        message_id=77,
    )

    set_cooldown.assert_not_called()


@pytest.mark.asyncio
async def test_manual_refresh_works_immediately_and_then_starts_cooldown(monkeypatch):
    account = _account()
    callback = _callback(f"{StatisticsKeyboards.REFRESH}:7")
    service_call = MagicMock(return_value=_account_stats())
    set_cooldown = MagicMock()
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(statistics_handler, "_check_cooldown", lambda *_args: 0)
    monkeypatch.setattr(statistics_handler, "_set_cooldown", set_cooldown)
    monkeypatch.setattr(StatisticsService, "get_account_stats", service_call)
    bot = _bot()

    await statistics_handler._refresh_stats(callback, bot)

    service_call.assert_called_once_with(account)
    set_cooldown.assert_called_once_with(100, 7)
    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    assert "👤 Аккаунт:" in bot.edit_message_text.await_args_list[-1].args[0]


@pytest.mark.asyncio
async def test_repeated_refresh_explains_remaining_wait_without_funpay_call(monkeypatch):
    account = _account()
    callback = _callback(f"{StatisticsKeyboards.REFRESH}:7")
    service_call = MagicMock()
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(statistics_handler, "_check_cooldown", lambda *_args: 12)
    monkeypatch.setattr(StatisticsService, "get_account_stats", service_call)

    await statistics_handler._refresh_stats(callback, _bot())

    callback.answer.assert_awaited_once_with(
        "⏳ Подождите 12 сек. перед следующим обновлением.",
        show_alert=True,
    )
    service_call.assert_not_called()


@pytest.mark.asyncio
async def test_statistics_error_does_not_show_raw_exception(monkeypatch):
    account = _account()
    monkeypatch.setattr(
        StatisticsService,
        "get_account_stats",
        lambda _account: {
            "success": False,
            "error": "HTTPConnectionPool(host='secret.proxy'): password=hidden",
        },
    )
    bot = _bot()

    await statistics_handler._load_and_show_stats(100, 100, account, bot, message_id=77)

    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "Не удалось получить данные аккаунта" in text
    assert "HTTPConnectionPool" not in text
    assert "secret.proxy" not in text


@pytest.mark.asyncio
async def test_back_from_single_account_statistics_returns_to_main_menu(monkeypatch):
    account = _account()
    monkeypatch.setattr(
        StatisticsService,
        "get_user_accounts",
        AsyncMock(return_value=[account]),
    )
    monkeypatch.setattr(
        statistics_handler.MainMenu,
        "get_keyboard",
        lambda _user_id: "main-keyboard",
    )
    callback = _callback(StatisticsKeyboards.BACK_LIST)
    bot = _bot()

    await statistics_handler._show_stats_entry_from_callback(callback, bot)

    bot.delete_message.assert_awaited_once_with(100, 77)
    assert bot.send_message.await_args.kwargs["reply_markup"] == "main-keyboard"


@pytest.mark.asyncio
async def test_back_from_statistics_submenu_never_requests_funpay(monkeypatch):
    account = _account()
    statistics_handler._stats_cache[(100, 7)] = _account_stats()
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    external_call = MagicMock(
        side_effect=AssertionError("FunPay must not be called on submenu back"),
    )
    monkeypatch.setattr(StatisticsService, "get_account_stats", external_call)
    bot = _bot()

    await statistics_handler._show_account_stats(
        _callback(f"{StatisticsKeyboards.BACK_ACCOUNT}:7"),
        bot,
        from_cache=True,
    )

    external_call.assert_not_called()
    assert bot.edit_message_text.await_count == 1
    assert "📊 <b>Статистика</b>" in bot.edit_message_text.await_args.args[0]
    assert bot.edit_message_text.await_args.args[0] != statistics_handler._LOADING_EMOJI


@pytest.mark.asyncio
async def test_back_without_account_cache_still_does_not_refresh(monkeypatch):
    account = _account()
    statistics_handler._stats_cache.pop((100, 7), None)
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    external_call = MagicMock(
        side_effect=AssertionError("Missing cache must not trigger FunPay"),
    )
    monkeypatch.setattr(StatisticsService, "get_account_stats", external_call)
    bot = _bot()

    await statistics_handler._show_account_stats(
        _callback(f"{StatisticsKeyboards.BACK_ACCOUNT}:7"),
        bot,
        from_cache=True,
    )

    external_call.assert_not_called()
    text = bot.edit_message_text.await_args.args[0]
    assert "Данные не загружены. Нажмите «Обновить»." in text
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text == "🔄 Обновить"


@pytest.mark.asyncio
async def test_lot_sort_uses_cache_without_second_funpay_request(monkeypatch):
    account = _account()
    first = _lot()
    second = dict(_lot(), description="Second", revenue_all=50000)
    statistics_handler._lots_cache[(100, 7)] = [first, second]
    monkeypatch.setattr(statistics_handler, "_get_account_by_callback", AsyncMock(return_value=account))
    monkeypatch.setattr(
        StatisticsService,
        "get_lot_stats",
        lambda _account: pytest.fail("FunPay must not be called while sorting cached lots"),
    )
    bot = _bot()

    await statistics_handler._sort_lots(
        _callback(f"{StatisticsKeyboards.LOT_SORT}:7:revenue"),
        bot,
    )

    assert statistics_handler._lots_cache[(100, 7)][0]["description"] == "Second"
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[3][1].style == "success"


@pytest.mark.asyncio
async def test_back_from_lot_detail_restores_cached_source_page(monkeypatch):
    account = _account()
    statistics_handler._lots_cache[(100, 7)] = [
        dict(_lot(), description=f"Game {index}")
        for index in range(1, 16)
    ]
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        StatisticsService,
        "get_lot_stats",
        lambda _account: pytest.fail(
            "FunPay must not be called when returning from a lot detail",
        ),
    )
    bot = _bot()

    await statistics_handler._show_lot_stats(
        _callback(f"{StatisticsKeyboards.BACK_LOTS}:7:2"),
        bot,
        from_cache=True,
    )

    assert bot.edit_message_text.await_count == 1
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text == "Game 11"
    assert markup.inline_keyboard[5][1].text == "2 / 2"


@pytest.mark.asyncio
async def test_lot_page_one_navigation_uses_cache_without_refresh(monkeypatch):
    account = _account()
    statistics_handler._lots_cache[(100, 7)] = [
        dict(_lot(), description=f"Game {index}")
        for index in range(1, 16)
    ]
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        StatisticsService,
        "get_lot_stats",
        lambda _account: pytest.fail(
            "FunPay must not be called while navigating to page one",
        ),
    )
    bot = _bot()

    await statistics_handler._show_lot_stats(
        _callback(f"{StatisticsKeyboards.LOT_STATS}:7:1"),
        bot,
    )

    assert bot.edit_message_text.await_count == 1
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text.startswith("🥇 ")
    assert markup.inline_keyboard[10][1].text == "1 / 2"


@pytest.mark.asyncio
async def test_lot_stats_main_entry_and_refresh_fetch_new_data(monkeypatch):
    account = _account()
    statistics_handler._lots_cache[(100, 7)] = [
        dict(_lot(), description="Cached Game"),
    ]
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    get_lot_stats = MagicMock(return_value={
        "success": True,
        "lots": [dict(_lot(), description="Fresh Game")],
        "username": account.username,
        "user_id": account.funpay_user_id,
    })
    monkeypatch.setattr(StatisticsService, "get_lot_stats", get_lot_stats)
    bot = _bot()

    await statistics_handler._show_lot_stats(
        _callback(f"{StatisticsKeyboards.LOT_STATS}:7"),
        bot,
    )

    get_lot_stats.assert_called_once_with(account)
    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert "Fresh Game" in markup.inline_keyboard[0][0].text


@pytest.mark.asyncio
async def test_page_prompt_reuses_same_message_and_keeps_state_on_error(monkeypatch):
    callback = _callback(
        f"{StatisticsKeyboards.LIST_PAGE_INPUT}:orders:7:4:2"
    )
    bot = _bot()
    state = SimpleNamespace(
        set_state=AsyncMock(),
        update_data=AsyncMock(),
        get_data=AsyncMock(return_value={
            "list_kind": "orders",
            "account_id": 7,
            "total_pages": 4,
            "current_page": 2,
            "prompt_message_id": 77,
        }),
        clear=AsyncMock(),
    )

    await statistics_handler._start_orders_page_input(callback, bot, state)
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 77
    assert "Всего страниц: <code>4</code>" in bot.edit_message_text.await_args.args[0]

    message = SimpleNamespace(
        text="99",
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=100),
        message_id=88,
        answer=AsyncMock(),
    )
    await statistics_handler._process_orders_page_input(message, bot, state)

    state.clear.assert_not_awaited()
    bot.delete_message.assert_awaited_with(100, 88)
    assert "Введите число от <code>1</code> до <code>4</code>" in bot.edit_message_text.await_args.args[0]


@pytest.mark.asyncio
async def test_valid_page_input_opens_requested_page_in_original_message(monkeypatch):
    show_orders = AsyncMock()
    monkeypatch.setattr(statistics_handler, "_show_active_orders", show_orders)
    bot = _bot()
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "list_kind": "orders",
            "account_id": 7,
            "total_pages": 4,
            "current_page": 2,
            "prompt_message_id": 77,
        }),
        clear=AsyncMock(),
    )
    message = SimpleNamespace(
        text="3",
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=100),
        message_id=88,
        answer=AsyncMock(),
    )

    await statistics_handler._process_orders_page_input(message, bot, state)

    state.clear.assert_awaited_once()
    fake_callback = show_orders.await_args.args[0]
    assert fake_callback.data == f"{StatisticsKeyboards.ACTIVE_ORDERS}:7:3"
    assert fake_callback.message.message_id == 77


def test_period_and_conversion_calculations_cover_all_ranges():
    now = datetime(2026, 7, 21, 12, 0, 0)
    orders = [
        {"price": 100, "parsed_date": now - timedelta(hours=1)},
        {"price": 200, "parsed_date": now - timedelta(days=3)},
        {"price": 300, "parsed_date": now - timedelta(days=20)},
        {"price": 400, "parsed_date": now - timedelta(days=90)},
    ]

    stats = StatisticsService._calc_period_stats(
        orders,
        now - timedelta(days=1),
        now - timedelta(days=7),
        now - timedelta(days=30),
    )
    conversion = StatisticsService._calc_conversion(
        {"day": 3, "week": 8, "month": 0, "all": 10},
        {"day": 1, "week": 2, "month": 0, "all": 0},
    )

    assert stats == {
        "day": 1,
        "day_sum": 100.0,
        "week": 2,
        "week_sum": 300.0,
        "month": 3,
        "month_sum": 600.0,
        "all": 4,
        "all_sum": 1000,
    }
    assert conversion == {"day": 75, "week": 80, "month": 0, "all": 100}


def test_available_funds_are_split_by_waiting_period():
    calls = []

    def get_finance_transactions(**kwargs):
        calls.append(kwargs)
        return [
            {"type": "withdrawal", "status": "waiting", "amount": -100, "status_text": "В процессе"},
            {"type": "withdrawal", "status": "waiting", "amount": -50, "status_text": "Выполнится через 1 час"},
            {"type": "withdrawal", "status": "waiting", "amount": -567, "status_text": "Выполнится через 4 часа"},
            {"type": "withdrawal", "status": "unknown", "amount": -250, "status_text": "Выполнится через 24 часа"},
            {"type": "withdrawal", "status": "waiting", "amount": -300, "status_text": "Выполнится через 2 дня"},
            {"type": "withdrawal", "status": "complete", "amount": -999, "status_text": "Завершено"},
            {"type": "payment", "status": "waiting", "amount": 999, "status_text": "Через час"},
        ]

    api = SimpleNamespace(get_finance_transactions=get_finance_transactions)

    assert StatisticsService._calc_available_funds(api) == {
        "hour": 150.0,
        "day": 817.0,
        "2day": 300.0,
    }
    assert calls == [{"transaction_filter": "withdraw", "max_pages": 10}]


def test_finance_transactions_use_withdraw_filter_and_follow_continuation():
    first_page = """
    <div class="dyn-table-body">
      <div class="tc-item transaction-status-waiting" data-transaction="10">
        <span class="tc-title">Вывод денег #10</span>
        <div class="tc-status">Выполнится через 4 часа</div>
        <div class="tc-price">− 567.00 <span class="unit">₽</span></div>
      </div>
    </div>
    <input type="hidden" name="continue" value="next-token">
    """
    second_page = """
    <div class="dyn-table-body">
      <div class="tc-item transaction-status-complete" data-transaction="9">
        <span class="tc-title">Вывод денег #9</span>
        <div class="tc-status">Завершено</div>
        <div class="tc-price">− 1000.00 <span class="unit">₽</span></div>
      </div>
    </div>
    <input type="hidden" name="continue" value="0">
    """
    responses = [first_page, second_page]
    calls = []
    account = Account("test-key")
    account.id = 10000001

    def method(request_method, api_method, **kwargs):
        calls.append((request_method, api_method, kwargs))
        return SimpleNamespace(content=responses.pop(0).encode())

    account.method = method
    transactions = account.get_finance_transactions(
        transaction_filter="withdraw",
        max_pages=10,
    )

    assert [(item["status_text"], item["amount"]) for item in transactions] == [
        ("Выполнится через 4 часа", -567.0),
        ("Завершено", -1000.0),
    ]
    assert [call[0:2] for call in calls] == [
        ("post", "users/transactions"),
        ("post", "users/transactions"),
    ]
    assert calls[0][2]["payload"] == {
        "user_id": 10000001,
        "continue": "",
        "filter": "withdraw",
    }
    assert calls[1][2]["payload"] == {
        "user_id": 10000001,
        "continue": "next-token",
        "filter": "withdraw",
    }


class _SettingsQuery:
    def filter_by(self, **_kwargs):
        return self

    def first(self):
        return None


class _SettingsSession:
    def query(self, _model):
        return _SettingsQuery()


@contextmanager
def _settings_session():
    yield _SettingsSession()


def test_account_statistics_service_builds_complete_payload(monkeypatch):
    api = SimpleNamespace(
        id=12345,
        username="seller",
        total_balance=500,
        currency="₽",
        get=lambda: None,
        get_user_profile=lambda: {"rating": 4.9, "reviews_count": 12},
        get_sales=lambda state, max_count: [_order("A1", state)],
    )
    monkeypatch.setattr(statistics_service_module, "get_session_sync", _settings_session)
    monkeypatch.setattr(StatisticsService, "_create_api_account", lambda _account: api)
    monkeypatch.setattr(
        StatisticsService,
        "_fetch_sales",
        lambda _api, state: [_order(f"{state}-1", state)],
    )
    monkeypatch.setattr(
        StatisticsService,
        "_calc_available_funds",
        lambda _api: {"hour": 10, "day": 20, "2day": 30},
    )

    result = StatisticsService.get_account_stats(_account())

    assert result["success"] is True
    assert result["active_orders_count"] == 1
    assert result["reviews_count"] == 12
    assert result["available_funds"] == {"hour": 10, "day": 20, "2day": 30}
    assert set(result["conversion"]) == {"day", "week", "month", "all"}


def test_lot_statistics_service_groups_sales_and_refunds(monkeypatch):
    now = datetime.utcnow()
    sale = dict(_order("S1", "closed"), parsed_date=now, description="Game", price=100)
    refund = dict(_order("R1", "refunded"), parsed_date=now, description="Game", price=40)
    api = SimpleNamespace(
        id=12345,
        username="seller",
        get=lambda: None,
        get_lots=lambda: [{
            "description": "Game",
            "url": "https://funpay.com/lots/offer?id=1",
        }],
    )
    monkeypatch.setattr(statistics_service_module, "get_session_sync", _settings_session)
    monkeypatch.setattr(StatisticsService, "_create_api_account", lambda _account: api)
    monkeypatch.setattr(
        StatisticsService,
        "_fetch_sales",
        lambda _api, state: [sale] if state == "closed" else [refund],
    )

    result = StatisticsService.get_lot_stats(_account())

    assert result["success"] is True
    assert len(result["lots"]) == 1
    lot = result["lots"][0]
    assert lot["sales_day"] == 1
    assert lot["revenue_all"] == 100
    assert lot["refunds_day"] == 1
    assert lot["refunds_sum_all"] == 40
    assert lot["url"] == "https://funpay.com/lots/offer?id=1"


def test_combined_service_ignores_failed_account_totals(monkeypatch):
    first = _account(1)
    second = _account(2)

    def account_stats(account):
        if account.id == 2:
            return {"success": False, "error": "offline"}
        return {
            "success": True,
            "user_id": 111,
            "username": "first",
            "balance": 500,
            "currency": "₽",
            "active_orders_count": 2,
            "sales_stats": _period(),
            "refund_stats": _period((0, 1, 2, 5), (0, 100, 250, 600)),
        }

    monkeypatch.setattr(StatisticsService, "get_account_stats", account_stats)

    result = StatisticsService.get_combined_stats([first, second])

    assert result["total_balance"] == 500
    assert result["total_active_orders"] == 2
    assert len(result["per_account"]) == 2
    assert result["per_account"][1]["success"] is False


def test_fetch_sales_uses_cursor_until_last_page(monkeypatch):
    pages = {
        0: [{"order_id": str(i)} for i in range(30, 5, -1)],
        "6": [{"order_id": str(i)} for i in range(5, 0, -1)],
    }
    starts = []

    def get_sales(state, start, max_count):
        starts.append(start)
        return pages[start]

    monkeypatch.setattr(statistics_service_module.time, "sleep", lambda _seconds: None)
    result = StatisticsService._fetch_sales(
        SimpleNamespace(get_sales=get_sales),
        "closed",
    )

    assert len(result) == 30
    assert starts == [0, "6"]


def test_fetch_sales_keeps_only_one_hundred_newest_operations(monkeypatch):
    first_page = [{"order_id": str(i)} for i in range(150, 50, -1)]
    calls = []

    def get_sales(state, start, max_count):
        calls.append(start)
        return first_page

    monkeypatch.setattr(statistics_service_module.time, "sleep", lambda _seconds: None)
    result = StatisticsService._fetch_sales(
        SimpleNamespace(get_sales=get_sales),
        "closed",
        max_items=100,
    )

    assert len(result) == 100
    assert result[0]["order_id"] == "150"
    assert result[-1]["order_id"] == "51"
    assert calls == [0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "callback_prefix", "payload_key", "show_method"),
    [
        (
            "get_recent_sales",
            StatisticsKeyboards.RECENT_SALES,
            "sales",
            statistics_handler._show_recent_sales,
        ),
        (
            "get_recent_refunds",
            StatisticsKeyboards.RECENT_REFUNDS,
            "refunds",
            statistics_handler._show_recent_refunds,
        ),
    ],
)
async def test_recent_operations_empty_states(
    monkeypatch,
    method_name,
    callback_prefix,
    payload_key,
    show_method,
):
    account = _account()
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        StatisticsService,
        method_name,
        lambda _account: {
            "success": True,
            payload_key: [],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    bot = _bot()

    await show_method(_callback(f"{callback_prefix}:7"), bot)

    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "━" in text
    assert "<a href=" not in text


@pytest.mark.asyncio
async def test_lot_statistics_empty_state(monkeypatch):
    account = _account()
    monkeypatch.setattr(
        statistics_handler,
        "_get_account_by_callback",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        StatisticsService,
        "get_lot_stats",
        lambda _account: {
            "success": True,
            "lots": [],
            "username": account.username,
            "user_id": account.funpay_user_id,
        },
    )
    bot = _bot()

    await statistics_handler._show_lot_stats(
        _callback(f"{StatisticsKeyboards.LOT_STATS}:7"),
        bot,
    )

    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert statistics_handler._separator("Статистика") in text
    assert "<a href=" not in text


@pytest.mark.asyncio
async def test_combined_statistics_without_active_accounts(monkeypatch):
    monkeypatch.setattr(
        StatisticsService,
        "get_user_accounts",
        AsyncMock(return_value=[_account(status=AccountStatus.PAUSED)]),
    )
    bot = _bot()

    await statistics_handler._show_combined_stats(
        _callback(StatisticsKeyboards.COMBINED),
        bot,
    )

    assert bot.edit_message_text.await_args_list[0].args[0] == (
        statistics_handler._LOADING_EMOJI
    )
    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert statistics_handler._separator("Общая статистика") in text
    assert "<b>" in text
    assert bot.edit_message_text.await_count == 2


@pytest.mark.asyncio
async def test_statistics_entry_without_accounts(monkeypatch):
    monkeypatch.setattr(
        StatisticsService,
        "get_user_accounts",
        AsyncMock(return_value=[]),
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=100),
        answer=AsyncMock(),
    )

    await statistics_handler._show_stats_entry(message, _bot())

    text = message.answer.await_args.args[0]
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert statistics_handler._separator("Статистика") not in text
    assert "Аккаунт не подключен" in text
    assert "открыть статистику" in text
    assert len(markup.inline_keyboard) == 1
    assert markup.inline_keyboard[0][0].style == "success"


@pytest.mark.asyncio
async def test_single_unavailable_account_shows_clear_status_without_loading(monkeypatch):
    account = _account(status=AccountStatus.ERROR)
    load_stats = AsyncMock()
    monkeypatch.setattr(
        StatisticsService,
        "get_user_accounts",
        AsyncMock(return_value=[account]),
    )
    monkeypatch.setattr(statistics_handler, "_load_and_show_stats", load_stats)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=100),
        answer=AsyncMock(),
    )

    await statistics_handler._show_stats_entry(message, _bot())

    text = message.answer.await_args.args[0]
    assert "Аккаунт недоступен" in text
    assert "Не удалось получить данные аккаунта" not in text
    assert "Мои аккаунты" in text
    load_stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_single_account_failed_refresh_uses_unavailable_status(monkeypatch):
    account = _account()
    monkeypatch.setattr(
        StatisticsService,
        "get_account_stats",
        lambda _account: {"success": False},
    )
    bot = _bot()

    await statistics_handler._load_and_show_stats(
        100,
        100,
        account,
        bot,
        message_id=77,
        single_account=True,
    )

    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "Аккаунт недоступен" in text
    assert "Не удалось получить данные аккаунта" not in text


def test_secondary_statistics_keyboards_follow_shared_design():
    error_markup = StatisticsKeyboards.account_error(7)
    combined_markup = StatisticsKeyboards.combined_stats()
    page_markup = StatisticsKeyboards.orders_page_input_cancel(7)
    empty_markup = StatisticsKeyboards.empty_list_back(7)

    assert [button.style for button in error_markup.inline_keyboard[0]] == [
        "primary",
        "primary",
    ]
    assert len(error_markup.inline_keyboard) == 1
    assert [button.text for button in error_markup.inline_keyboard[0]] == [
        "🔄 Повторить",
        "👤 К аккаунту",
    ]
    assert combined_markup.inline_keyboard[0][0].style == "primary"
    assert page_markup.inline_keyboard[0][0].style == "danger"
    assert empty_markup.inline_keyboard[0][0].style is None
