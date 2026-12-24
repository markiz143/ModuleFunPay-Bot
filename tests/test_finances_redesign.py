from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from database.models import AccountSettings, WorkerState
from telegram.handlers.settings import finances
from telegram.keyboards.settings_finances_kb import FinancesKeyboards
from telegram.locales import ru
from workers import session_refresher


def _buttons(markup):
    return [
        button
        for row in markup.inline_keyboard
        for button in row
    ]


def test_withdrawal_menu_uses_requested_actions_and_compact_amounts():
    disabled = FinancesKeyboards.withdrawal_menu(
        3,
        False,
        None,
        500,
        100,
        s=ru,
    )
    enabled = FinancesKeyboards.withdrawal_menu(
        3,
        True,
        None,
        500,
        100,
        s=ru,
    )

    assert disabled.inline_keyboard[0][0].text == "▶️ Запустить"
    assert disabled.inline_keyboard[0][0].style == "success"
    assert enabled.inline_keyboard[0][0].text == "⏸ Отключить"
    assert enabled.inline_keyboard[0][0].style == "danger"

    labels = [button.text for button in _buttons(disabled)]
    assert "💰 Минимальная сумма: 500" in labels
    assert "💰 Оставлять на балансе: 100" in labels
    assert "📜 История" in labels


@pytest.mark.parametrize(
    ("markup", "selected_text"),
    [
        (
            FinancesKeyboards.min_amount_picker(3, 500, s=ru),
            "500 ₽",
        ),
        (
            FinancesKeyboards.reserve_picker(3, 100, s=ru),
            "100 ₽",
        ),
        (
            FinancesKeyboards.balance_threshold_picker(3, 1000, s=ru),
            "1 000 ₽",
        ),
    ],
)
def test_finance_amount_pickers_highlight_selected_value(
    markup,
    selected_text,
):
    selected = next(
        button
        for button in _buttons(markup)
        if button.text == selected_text
    )
    assert selected.style == "success"


@pytest.mark.parametrize(
    ("markup", "selected_text"),
    [
        (
            FinancesKeyboards.min_amount_picker(3, 750, s=ru),
            "✏️ Указать своё: 750 ₽",
        ),
        (
            FinancesKeyboards.reserve_picker(3, 750, s=ru),
            "✏️ Указать своё: 750 ₽",
        ),
        (
            FinancesKeyboards.balance_threshold_picker(3, 1750, s=ru),
            "✏️ Указать своё: 1 750 ₽",
        ),
    ],
)
def test_finance_custom_amount_button_shows_and_highlights_value(
    markup,
    selected_text,
):
    selected = next(
        button
        for button in _buttons(markup)
        if button.text == selected_text
    )
    assert selected.style == "success"


def test_schedule_uses_button_color_without_state_emoji():
    markup = FinancesKeyboards.schedule_picker(3, "weekly", s=ru)
    buttons = _buttons(markup)

    assert all(not button.text.startswith(("🟢", "🔴")) for button in buttons)
    selected = next(
        button
        for button in buttons
        if button.text == "📅 Раз в неделю"
    )
    assert selected.style == "success"


def test_balance_menu_and_report_use_requested_actions_and_selection():
    enabled = FinancesKeyboards.balance_menu(3, True, 1000, s=ru)
    disabled = FinancesKeyboards.balance_menu(3, False, 1000, s=ru)
    report = FinancesKeyboards.report_menu(3, s=ru)

    assert enabled.inline_keyboard[0][0].text == "⏸ Остановить"
    assert enabled.inline_keyboard[0][0].style == "danger"
    assert disabled.inline_keyboard[0][0].text == "▶️ Запустить"
    assert disabled.inline_keyboard[0][0].style == "success"

    month = next(
        button
        for button in _buttons(report)
        if button.text == "Месяц"
    )
    assert month.style == "success"


def test_withdrawal_history_keyboard_has_date_filter_and_reset():
    unfiltered = FinancesKeyboards.withdrawal_history(3, s=ru)
    filtered = FinancesKeyboards.withdrawal_history(
        3,
        date_filter="29.07.2026",
        s=ru,
    )

    assert unfiltered.inline_keyboard[0][0].text == "🔎 Фильтр по дате"
    assert unfiltered.inline_keyboard[0][0].callback_data == (
        "set_wd:history_date:3"
    )
    assert len(unfiltered.inline_keyboard[0]) == 1
    assert unfiltered.inline_keyboard[1][0].text == "🗑 Очистить"
    assert unfiltered.inline_keyboard[1][0].style == "danger"
    assert unfiltered.inline_keyboard[2][0].text == ru.btn_back

    assert filtered.inline_keyboard[0][0].text == "📅 29.07.2026"
    assert filtered.inline_keyboard[0][1].text == "❌ Сбросить дату"
    assert filtered.inline_keyboard[0][1].callback_data == (
        "set_wd:history_date_reset:3"
    )
    assert len(filtered.inline_keyboard[0]) == 2
    assert filtered.inline_keyboard[1][0].text == "🗑 Очистить"
    assert filtered.inline_keyboard[1][0].style == "danger"
    assert filtered.inline_keyboard[2][0].text == ru.btn_back


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "handler",
        "callback_data",
        "field",
        "value",
        "show_name",
        "refreshed_data",
    ),
    [
        (
            finances._set_min_amount,
            "set_wd:min_set:3:500",
            "withdrawal_min_amount",
            500,
            "_show_min_amount",
            "set_wd:min:3",
        ),
        (
            finances._set_schedule,
            "set_wd:sched_set:3:weekly",
            "withdrawal_schedule",
            "weekly",
            "_show_schedule",
            "set_wd:schedule:3",
        ),
        (
            finances._set_reserve,
            "set_wd:res_set:3:100",
            "withdrawal_reserve",
            100,
            "_show_reserve",
            "set_wd:reserve:3",
        ),
        (
            finances._set_threshold,
            "set_bn:thr_set:3:1000",
            "balance_threshold",
            1000,
            "_show_threshold",
            "set_bn:threshold:3",
        ),
    ],
)
async def test_finance_setters_refresh_the_same_picker(
    monkeypatch,
    handler,
    callback_data,
    field,
    value,
    show_name,
    refreshed_data,
):
    update_setting = AsyncMock()
    show_picker = AsyncMock()
    monkeypatch.setattr(
        finances.SettingsService,
        "update_setting",
        update_setting,
    )
    monkeypatch.setattr(finances, show_name, show_picker)

    refreshed_call = SimpleNamespace(data=refreshed_data)
    callback = MagicMock()
    callback.data = callback_data
    callback.model_copy.return_value = refreshed_call
    bot = MagicMock()

    await handler(callback, bot)

    update_setting.assert_awaited_once_with(3, field, value)
    show_picker.assert_awaited_once_with(refreshed_call, bot)


@pytest.mark.asyncio
async def test_empty_withdrawal_history_has_only_title(monkeypatch):
    monkeypatch.setattr(
        finances.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(
            funpay_user_id=None,
            username="test",
        )),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_withdrawal_logs",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "count_withdrawal_logs",
        AsyncMock(return_value=0),
    )
    timezone_settings = SimpleNamespace(timezone_offset=0)
    monkeypatch.setattr(
        finances.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=timezone_settings),
    )

    callback = SimpleNamespace(
        data="set_wd:history:3",
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=10),
            message_id=20,
        ),
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())

    await finances._show_withdrawal_history(callback, bot)

    text = bot.edit_message_text.await_args.args[0]
    assert text == "📜 <b>История</b>"
    assert "пока не было" not in text
    assert "────" not in text


@pytest.mark.asyncio
async def test_withdrawal_history_uses_detailed_grouped_log_format(
    monkeypatch,
):
    timezone_settings = SimpleNamespace(
        timezone_offset=0,
        timezone_name="Europe/London",
    )
    created_at = datetime.now(
        finances.timezone_for_settings(timezone_settings)
    ).replace(
        hour=12,
        minute=34,
        second=0,
        microsecond=0,
    )
    monkeypatch.setattr(
        finances.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=3)),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_withdrawal_logs",
        AsyncMock(return_value=[
            SimpleNamespace(
                created_at=created_at,
                method="sbp",
                amount=2500.0,
                commission=25.0,
                status="completed",
                withdrawal_id="WITHDRAWAL-123",
                error_message=None,
            ),
        ]),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "count_withdrawal_logs",
        AsyncMock(return_value=1),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=timezone_settings),
    )
    callback = SimpleNamespace(
        data="set_wd:history:3",
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=10),
            message_id=20,
        ),
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())

    await finances._show_withdrawal_history(callback, bot)

    text = bot.edit_message_text.await_args.args[0]
    assert "📜 <b>История</b>" in text
    assert "📅 <b>Сегодня</b>" in text
    expected_time = created_at.astimezone(
        finances.timezone_for_settings(timezone_settings)
    ).strftime("%H:%M")
    assert f"<code>{expected_time}</code>  ✅ Вывод выполнен" in text
    assert "· 📱 Способ: <code>СБП</code>" in text
    assert "· 💰 Сумма: <code>2 500 ₽</code>" in text
    assert "· 💸 Комиссия: <code>25 ₽</code>" in text
    assert "· 📥 Получено: <code>2 475 ₽</code>" in text
    assert "· 🧾 ID операции: <code>WITHDRAWAL-123</code>" in text


@pytest.mark.asyncio
async def test_withdrawal_history_date_filter_is_applied_before_limit(
    monkeypatch,
):
    monkeypatch.setattr(
        finances.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=3)),
    )
    get_logs = AsyncMock(return_value=[])
    monkeypatch.setattr(
        finances.SettingsService,
        "get_withdrawal_logs",
        get_logs,
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "count_withdrawal_logs",
        AsyncMock(return_value=0),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=SimpleNamespace(timezone_offset=3)),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "withdrawal_history_filter_account_id": 3,
            "withdrawal_history_filter_date": "2026-07-29",
        }),
        set_state=AsyncMock(),
    )
    callback = SimpleNamespace(
        data="set_wd:history:3",
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=10),
            message_id=20,
        ),
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())

    await finances._show_withdrawal_history(callback, bot, state)

    get_logs.assert_awaited_once_with(
        3,
        limit=10,
        offset=0,
        date_from=datetime(2026, 7, 28, 21, tzinfo=timezone.utc),
        date_to=datetime(2026, 7, 29, 21, tzinfo=timezone.utc),
    )
    markup = bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text == "📅 29.07.2026"


def test_balance_notification_rearms_only_after_dropping_below_threshold(
    monkeypatch,
    sync_session,
):
    @contextmanager
    def session_context():
        session = sync_session()
        try:
            yield session
        finally:
            session.close()

    old_notification = datetime.now(timezone.utc) - timedelta(days=7)
    with session_context() as session:
        session.add(AccountSettings(
            account_id=3,
            balance_notification_enabled=True,
            balance_threshold=1000,
        ))
        session.add(WorkerState(
            account_id=3,
            last_balance_notification=old_notification,
        ))
        session.commit()

    monkeypatch.setattr(
        "database.session.get_session_sync",
        session_context,
    )
    monkeypatch.setattr(
        session_refresher,
        "format_balance_notification",
        lambda *_args: ("text", None),
    )
    def submit_confirmed(coro):
        coro.close()
        return SimpleNamespace(result=lambda timeout: True)

    submit_notification = MagicMock(side_effect=submit_confirmed)
    monkeypatch.setattr(
        session_refresher.runtime,
        "submit",
        submit_notification,
    )

    session_refresher._check_balance_notification(
        object(),
        account_id=3,
        user_id=1,
        balance=1500,
        fp_username="test",
    )
    submit_notification.assert_not_called()

    session_refresher._check_balance_notification(
        object(),
        account_id=3,
        user_id=1,
        balance=900,
        fp_username="test",
    )
    with session_context() as session:
        state = session.query(WorkerState).filter_by(account_id=3).one()
        assert state.last_balance_notification is None

    session_refresher._check_balance_notification(
        object(),
        account_id=3,
        user_id=1,
        balance=1200,
        fp_username="test",
    )
    session_refresher._check_balance_notification(
        object(),
        account_id=3,
        user_id=1,
        balance=1300,
        fp_username="test",
    )
    submit_notification.assert_called_once()


@pytest.mark.asyncio
async def test_finance_main_screens_hide_status_and_unset_method(monkeypatch):
    monkeypatch.setattr(
        finances.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(
            funpay_user_id=None,
            username="test",
        )),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=SimpleNamespace(
            auto_withdrawal_enabled=False,
            withdrawal_method=None,
            withdrawal_min_amount=500,
            withdrawal_reserve=100,
            balance_notification_enabled=False,
            balance_threshold=1000,
        )),
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10),
        message_id=20,
    )

    withdrawal_callback = SimpleNamespace(
        data="set_wd:3",
        from_user=SimpleNamespace(id=1),
        message=message,
    )
    await finances._show_withdrawal_menu(withdrawal_callback, bot)
    withdrawal_text = bot.edit_message_text.await_args.args[0]

    assert "Статус:" not in withdrawal_text
    assert "Способ вывода не настроен" not in withdrawal_text

    balance_callback = SimpleNamespace(
        data="set_bn:3",
        from_user=SimpleNamespace(id=1),
        message=message,
    )
    await finances._show_balance_menu(balance_callback, bot)
    balance_text = bot.edit_message_text.await_args.args[0]

    assert balance_text == "💰 Уведомление о балансе"
    assert "Статус:" not in balance_text
    assert "────" not in balance_text


@pytest.mark.asyncio
async def test_financial_report_offloads_database_calculation(monkeypatch):
    monkeypatch.setattr(
        finances.AccountService,
        "get_account_by_id",
        AsyncMock(
            return_value=SimpleNamespace(
                username="seller",
                funpay_user_id=123,
                golden_key_encrypted="encrypted",
                proxy_encrypted=None,
            )
        ),
    )
    monkeypatch.setattr(
        finances.SettingsService,
        "get_or_create_settings",
        AsyncMock(return_value=SimpleNamespace(timezone_offset=3)),
    )
    monkeypatch.setattr(
        finances,
        "show_settings_loading",
        AsyncMock(),
    )

    fp = SimpleNamespace(total_balance=1000, get=lambda: None)
    encryption = SimpleNamespace(decrypt=lambda _value: "golden-key")
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: encryption,
    )
    monkeypatch.setattr(
        "funpay_api.account.Account",
        lambda **_kwargs: fp,
    )

    offloaded = []

    async def fake_to_thread(function, *args, **kwargs):
        offloaded.append(function.__name__)
        if function.__name__ == "_load_report_values":
            return {
                "withdrawals_count": 0,
                "withdrawals_sum": 0,
                "withdrawals_commission": 0,
                "withdrawals_received": 0,
                "sales_count": 0,
                "confirmed_count": 0,
                "refunds_count": 0,
                "gross_sales": 0,
                "refund_amount": 0,
                "funpay_commission": 0,
            }
        return function(*args, **kwargs)

    monkeypatch.setattr(finances.asyncio, "to_thread", fake_to_thread)

    callback = SimpleNamespace(
        data="set_report:3:month",
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=10),
            message_id=20,
        ),
        answer=AsyncMock(),
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())

    await finances.handle_report(callback, bot, SimpleNamespace())

    assert offloaded[0] == "_load_report_values"
    assert len(offloaded) == 2
    bot.edit_message_text.assert_awaited_once()
