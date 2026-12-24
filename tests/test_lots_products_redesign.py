from datetime import datetime, timezone
from inspect import getsource
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import funpay_api.account as funpay_account
import services.encryption_service as encryption_service
from telegram.handlers.settings import lots_products
from telegram.handlers.settings import sales_orders
from telegram.keyboards.settings_lots_kb import LotsKeyboards
from telegram.locales import ru


def _buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


def test_lot_title_links_to_funpay_and_escapes_name():
    assert lots_products._lot_title_link(42, "Ключ <VIP>") == (
        '<a href="https://funpay.com/lots/offer?id=42">'
        "Ключ &lt;VIP&gt;</a>"
    )


def test_my_lots_places_refresh_above_back_in_separate_rows():
    markup = LotsKeyboards.my_lots(
        7,
        [],
        page=1,
        total_pages=1,
        s=ru,
    )

    assert [button.text for button in markup.inline_keyboard[-3]] == [
        "🔍 Поиск"
    ]
    assert markup.inline_keyboard[-3][0].style is None
    assert [button.text for button in markup.inline_keyboard[-2]] == [
        "🔄 Обновить список"
    ]
    assert [button.text for button in markup.inline_keyboard[-1]] == [
        ru.btn_back
    ]


def test_lot_detail_starts_with_direct_colored_activation_action():
    active = LotsKeyboards.lot_detail(7, 42, True, page=3, s=ru)
    inactive = LotsKeyboards.lot_detail(7, 42, False, page=3, s=ru)
    active_buttons = _buttons(active)
    inactive_buttons = _buttons(inactive)

    assert active_buttons[0].text == "⏸ Деактивировать лот"
    assert active_buttons[0].callback_data == "set_lots:deact:7:42:3:0"
    assert active_buttons[0].style == "danger"
    assert inactive_buttons[0].text == "▶️ Активировать лот"
    assert inactive_buttons[0].callback_data == "set_lots:deact:7:42:3:1"
    assert inactive_buttons[0].style == "success"
    assert all(
        "deact_confirm" not in (button.callback_data or "")
        for button in active_buttons + inactive_buttons
    )
    assert active_buttons[-3].text == "📊 Статистика"
    assert active_buttons[-3].callback_data == "set_lots:stats:7:42:3"
    assert active_buttons[-2].text == "🗑 Удалить лот"
    assert active_buttons[-2].callback_data == "set_lots:del:7:42:3"
    assert active_buttons[-1].text == ru.btn_back
    assert active_buttons[-1].callback_data == "set_lots:7:3"
    assert active_buttons[-1].style is None


def test_lot_search_supports_id_url_partial_and_fuzzy_name():
    lots = [
        {"lot_id": 9, "description": "Набор редких предметов № 9"},
        {"lot_id": 10, "description": "Подарочная карта Steam"},
        {"lot_id": 11, "description": "Набор обычных предметов"},
    ]

    assert [lot["lot_id"] for lot in lots_products._match_lots(lots, "9")] == [9]
    assert [
        lot["lot_id"]
        for lot in lots_products._match_lots(
            lots,
            "https://funpay.com/lots/offer?id=10",
        )
    ] == [10]
    assert [
        lot["lot_id"]
        for lot in lots_products._match_lots(lots, "подарочная")
    ] == [10]
    fuzzy = lots_products._match_lots(lots, "набор редких предмтов")
    assert fuzzy
    assert fuzzy[0]["lot_id"] == 9


def test_search_result_detail_returns_to_same_search_page():
    results = LotsKeyboards.lot_search_results(
        7,
        [{"lot_id": 42, "description": "Тест", "price": 10, "currency": "₽"}],
        page=2,
        total_pages=3,
        source_page=4,
        s=ru,
    )
    detail_button = results.inline_keyboard[0][0]
    detail = LotsKeyboards.lot_detail(7, 42, True, page=-2, s=ru)

    assert detail_button.callback_data == "set_lots:lot:7:42:-2"
    assert detail.inline_keyboard[-1][0].callback_data == (
        "set_lots:search_page:7:2"
    )


@pytest.mark.asyncio
async def test_lot_search_flow_renders_ranked_cached_results(monkeypatch):
    monkeypatch.setattr(lots_products, "_lots_cache", {})
    lots_products._store_lots_cache(
        7,
        [
            {"lot_id": 9, "description": "Набор предметов № 9", "price": 90},
            {"lot_id": 10, "description": "Подарочная карта", "price": 100},
        ],
    )
    monkeypatch.setattr(
        lots_products.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=7)),
    )

    class FakeState:
        def __init__(self):
            self.data = {
                "lot_search_account_id": 7,
                "lot_search_source_page": 2,
                "lot_search_prompt_message_id": 20,
            }
            self.state = "waiting"

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kwargs):
            self.data.update(kwargs)

        async def set_state(self, value):
            self.state = value

        async def clear(self):
            self.data.clear()
            self.state = None

    state = FakeState()
    message = SimpleNamespace(
        text="набор предметов",
        from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(id=10),
        message_id=30,
    )
    bot = SimpleNamespace(
        delete_message=AsyncMock(),
        edit_message_text=AsyncMock(),
    )

    await lots_products._process_lot_search(message, bot, state)

    text = bot.edit_message_text.await_args.args[0]
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert "Найдено: <code>1</code>" in text
    assert markup.inline_keyboard[0][0].text.startswith("📦 Набор предметов № 9")
    assert markup.inline_keyboard[0][0].callback_data == (
        "set_lots:lot:7:9:-1"
    )
    assert state.state is None


def test_lot_detail_text_uses_circles_and_combines_sales_sum():
    text = lots_products._render_lot_detail_text(
        lot_id=42,
        lot_name="Ключ <VIP>",
        price="150 ₽",
        delivery_count=6,
        sales_count=4,
        sales_sum=1250,
        currency="₽",
    )

    assert '<a href="https://funpay.com/lots/offer?id=42">' in text
    assert "Ключ &lt;VIP&gt;</a>" in text
    assert "Автоподнятие:" not in text
    assert "Автовыдача: <code>🟢 (6 шт.)</code>" in text
    assert "Продаж: <code>4 (1 250 ₽)</code>" in text
    assert " Да" not in text
    assert " Нет" not in text
    assert "Статус:" not in text
    assert "Выручка:" not in text


def test_lot_statistics_render_sales_and_refunds_for_all_periods():
    values = {
        "sales": {
            "day": (1, 100),
            "week": (2, 250),
            "month": (3, 400),
            "all": (4, 550),
        },
        "refunds": {
            "day": (0, 0),
            "week": (1, 50),
            "month": (2, 100),
            "all": (3, 150),
        },
    }

    text = lots_products._render_lot_statistics(
        lot_id=42,
        lot_name="Тестовый лот",
        currency="₽",
        statistics=values,
    )

    assert "✅ <b>Продажи</b>" in text
    assert "Сегодня: <code>1 (100 ₽)</code>" in text
    assert "За всё время: <code>4 (550 ₽)</code>" in text
    assert "↩️ <b>Возвраты</b>" in text
    assert "За неделю: <code>1 (50 ₽)</code>" in text
    assert "За всё время: <code>3 (150 ₽)</code>" in text
    assert "📦" not in text
    assert "Тестовый лот" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target_value", "target_active"),
    [("0", False), ("1", True)],
)
async def test_lot_activation_uses_explicit_target_without_deletion(
    monkeypatch,
    target_value,
    target_active,
):
    monkeypatch.setattr(lots_products, "_lots_cache", {})
    lots_products._store_lots_cache(
        7,
        [{
            "lot_id": 42,
            "description": "Тест",
            "active": not target_active,
        }],
    )
    monkeypatch.setattr(
        lots_products.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(
            golden_key_encrypted="encrypted",
            proxy_encrypted=None,
        )),
    )
    encryption = MagicMock()
    encryption.decrypt.return_value = "golden-key"
    monkeypatch.setattr(
        encryption_service,
        "get_encryption_service",
        lambda: encryption,
    )
    fp = MagicMock()
    monkeypatch.setattr(funpay_account, "Account", MagicMock(return_value=fp))
    monkeypatch.setattr(
        lots_products,
        "show_settings_loading",
        AsyncMock(),
    )
    show_detail = AsyncMock()
    monkeypatch.setattr(lots_products, "_show_lot_detail", show_detail)
    refreshed = MagicMock()
    callback = MagicMock()
    callback.data = f"set_lots:deact:7:42:3:{target_value}"
    callback.from_user.id = 1
    callback.model_copy.return_value = refreshed
    bot = MagicMock()

    await lots_products._deactivate_lot(callback, bot)

    fp.get_lot_info.assert_not_called()
    fp.set_lot_active.assert_called_once_with(42, target_active)
    assert not hasattr(fp, "delete_lot") or not fp.delete_lot.called
    assert lots_products._get_cached_lots(7)[0]["active"] is target_active
    show_detail.assert_awaited_once_with(refreshed, bot)


@pytest.mark.asyncio
async def test_auto_delivery_from_my_lots_uses_cached_real_name(monkeypatch):
    monkeypatch.setattr(lots_products, "_lots_cache", {})
    lots_products._store_lots_cache(
        7,
        [{"lot_id": 42, "description": "Набор предметов № 9"}],
    )
    monkeypatch.setattr(
        sales_orders.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=7)),
    )
    monkeypatch.setattr(
        sales_orders.SettingsService,
        "get_products_count",
        AsyncMock(return_value=0),
    )
    monkeypatch.setattr(
        sales_orders.SettingsService,
        "get_products_total_delivered",
        AsyncMock(return_value=0),
    )
    monkeypatch.setattr(
        sales_orders.SettingsService,
        "get_lot_delivery_config",
        AsyncMock(return_value=None),
    )
    callback = SimpleNamespace(
        data="set_ad:lot:7:42:from_lots:3",
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await sales_orders._show_lot_detail(callback, MagicMock(), MagicMock())

    text = callback.message.edit_text.await_args.args[0]
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert "Набор предметов № 9" in text
    assert markup.inline_keyboard[-1][0].callback_data == (
        "set_lots:lot:7:42:3"
    )


def test_lot_statistics_periods_use_calendar_day_week_and_month():
    periods = dict(
        lots_products._lot_statistics_periods(
            datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)
        )
    )

    assert periods["day"] == datetime(
        2026,
        7,
        28,
        21,
        0,
        tzinfo=timezone.utc,
    )
    assert periods["week"] == datetime(2026, 7, 26, 21, 0, tzinfo=timezone.utc)
    assert periods["month"] == datetime(2026, 6, 30, 21, 0, tzinfo=timezone.utc)
    assert periods["all"] is None


def test_raise_logs_use_grouped_detailed_format():
    logs = [
        SimpleNamespace(
            created_at=datetime(2026, 7, 29, 12, 30, tzinfo=timezone.utc),
            category_name="Игры <PC>",
            lots_raised=4,
            lots_skipped=1,
        )
    ]

    text = lots_products._render_raise_logs(logs)

    assert "📜 <b>Логи автоподнятия</b>" in text
    assert "✅ Лоты подняты" in text
    assert "Категория: <code>Игры &lt;PC&gt;</code>" in text
    assert "Поднято: <code>4 шт.</code>" in text
    assert "Пропущено: <code>1 шт.</code>" in text


def test_raise_log_keyboard_matches_common_filter_and_pagination_contract():
    markup = LotsKeyboards.raise_log(
        7,
        page=2,
        total_pages=3,
        date_filter="29.07.2026",
        s=ru,
    )

    assert markup.inline_keyboard[0][0].text == "📅 29.07.2026"
    assert markup.inline_keyboard[1][0].text == "❌ Сбросить дату"
    pagination = markup.inline_keyboard[2]
    assert [button.text for button in pagination] == ["◀️", "2 / 3", "▶️"]
    assert pagination[0].style == "primary"
    assert pagination[1].callback_data == "set_raise:log_page_input:7:3:2"
    assert pagination[2].style == "primary"
    assert markup.inline_keyboard[-1][0].text == ru.btn_back


def test_price_prompt_no_longer_asks_to_send_price():
    source = getsource(lots_products._start_change_price)

    assert "Введите новую цену:" in source
    assert "Отправьте цену" not in source


def test_my_lots_description_and_activation_confirmation_are_removed():
    source = getsource(lots_products)

    assert "Все ваши лоты на FunPay." not in source
    assert not hasattr(LotsKeyboards, "deactivate_confirm")


def test_price_result_uses_gray_back_button():
    markup = LotsKeyboards.price_result(7, 42, page=3, s=ru)
    button = markup.inline_keyboard[0][0]

    assert button.text == ru.btn_back
    assert button.callback_data == "set_lots:lot:7:42:3"
    assert button.style is None
