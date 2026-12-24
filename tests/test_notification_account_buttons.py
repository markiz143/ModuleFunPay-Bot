import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from database.models import (
    AccountStatus,
    FunPayAccount,
    MessageLog,
    OrderLog,
    User,
    WorkerState,
)
from telegram.handlers import accounts as accounts_handler
from telegram.handlers import notification_callbacks as callbacks
from workers import notification_formatter as formatter
from workers import session_refresher


class _Callback:
    def __init__(self, data: str):
        self.data = data
        self.from_user = SimpleNamespace(id=1000000001)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=1000000001))
        self.answer = AsyncMock()

    def model_copy(self, update: dict):
        copied = _Callback(update.get("data", self.data))
        copied.message = self.message
        copied.from_user = self.from_user
        copied.answer = self.answer
        return copied


def _buttons(keyboard):
    return [button for row in keyboard.inline_keyboard for button in row]


def test_order_actions_accept_account_aware_and_legacy_callbacks():
    assert callbacks._parse_order_action(
        "ntf_write:12:ABC-123",
        "ntf_write:",
    ) == (12, "ABC-123")
    assert callbacks._parse_order_action(
        "ntf_write:ABC-123",
        "ntf_write:",
    ) == (None, "ABC-123")


@pytest.mark.asyncio
async def test_order_action_uses_recorded_owner_account(async_session, monkeypatch):
    user_id = 1000000001
    async with async_session() as session:
        session.add(User(id=user_id, username="owner-test"))
        session.add_all([
            FunPayAccount(
                id=11,
                user_id=user_id,
                username="wrong-account",
                golden_key_encrypted="key-11",
                status=AccountStatus.ACTIVE,
            ),
            FunPayAccount(
                id=12,
                user_id=user_id,
                username="owner-account",
                golden_key_encrypted="key-12",
                status=AccountStatus.ACTIVE,
            ),
        ])
        session.add(OrderLog(
            account_id=12,
            order_id="ORDER-OWNER",
            lot_id=123,
            lot_name="Lot",
            buyer="Buyer",
            amount=10,
            status="paid",
        ))
        await session.commit()

    wrong_fp = Mock()
    wrong_fp.get_order_details.return_value = {"chat_id": "wrong-chat"}
    owner_fp = Mock()
    owner_fp.get_order_details.return_value = {"chat_id": "owner-chat"}
    manager = SimpleNamespace(_account_workers={
        11: {"fp_account": wrong_fp},
        12: {"fp_account": owner_fp},
    })
    monkeypatch.setattr(callbacks, "get_session", async_session)

    account_id, fp_account, chat_id = await callbacks._get_account_by_order(
        manager,
        user_id,
        "ORDER-OWNER",
    )

    assert (account_id, fp_account, chat_id) == (12, owner_fp, "owner-chat")
    wrong_fp.get_order_details.assert_not_called()
    owner_fp.get_order_details.assert_called_once_with("ORDER-OWNER")


@pytest.mark.asyncio
async def test_chat_action_uses_recorded_owner_account(async_session, monkeypatch):
    user_id = 1000000002
    async with async_session() as session:
        session.add(User(id=user_id, username="chat-owner-test"))
        session.add_all([
            FunPayAccount(
                id=21,
                user_id=user_id,
                username="wrong-chat-account",
                golden_key_encrypted="key-21",
                status=AccountStatus.ACTIVE,
            ),
            FunPayAccount(
                id=22,
                user_id=user_id,
                username="owner-chat-account",
                golden_key_encrypted="key-22",
                status=AccountStatus.ACTIVE,
            ),
        ])
        session.add(MessageLog(
            account_id=22,
            chat_id="chat-owner",
            chat_name="Buyer",
            direction="received",
            message_type="manual",
        ))
        await session.commit()

    wrong_fp = Mock()
    owner_fp = Mock()
    manager = SimpleNamespace(_account_workers={
        21: {"fp_account": wrong_fp},
        22: {"fp_account": owner_fp},
    })
    monkeypatch.setattr(callbacks, "get_session", async_session)

    account_id, fp_account = await callbacks._get_account_by_chat(
        manager,
        user_id,
        "chat-owner",
    )

    assert (account_id, fp_account) == (22, owner_fp)
    wrong_fp.get_chat_history.assert_not_called()


@pytest.mark.parametrize("is_brief", [False, True])
def test_account_down_buttons_keep_actions_and_styles(is_brief):
    _, keyboard = formatter.format_account_down_notification(
        "SellerSix",
        "golden_key истёк",
        "13.07.2026",
        "12:00",
        is_brief=is_brief,
    )

    buttons = _buttons(keyboard)
    assert [(button.callback_data, button.style) for button in buttons] == [
        ("ntf_reconnect:SellerSix", "success"),
        ("ntf_update_key:SellerSix", "primary"),
    ] + ([] if is_brief else [("ntf_account:SellerSix", None)])
    assert [len(row) for row in keyboard.inline_keyboard] == (
        [2] if is_brief else [2, 1]
    )


@pytest.mark.parametrize("is_brief", [False, True])
def test_account_down_hides_technical_error_details(is_brief):
    text, _ = formatter.format_account_down_notification(
        "SellerSix",
        "SOCKSHTTPSConnectionPool(host='funpay.com'): Max retries exceeded",
        "13.07.2026",
        "12:00",
        is_brief=is_brief,
    )

    assert "Прокси не смог установить соединение с FunPay" in text
    assert "<code>SellerSix</code>" in text
    assert "ConnectionPool" not in text
    assert "Max retries" not in text


def test_account_restored_navigation_is_gray_and_text_is_concise():
    detailed_text, detailed = formatter.format_account_restored_notification(
        "SellerSix",
        12,
        "13.07.2026",
        "12:00",
    )
    brief_text, brief = formatter.format_account_restored_notification(
        "SellerSix",
        12,
        "13.07.2026",
        "12:00",
        is_brief=True,
    )

    assert [(button.callback_data, button.style) for button in _buttons(detailed)] == [
        ("ntf_account:SellerSix", None),
    ]
    assert [(button.callback_data, button.style) for button in _buttons(brief)] == [
        ("ntf_account:SellerSix", None),
    ]
    assert "Был недоступен" not in detailed_text
    assert "Все функции восстановлены" not in detailed_text
    assert "12 мин" not in detailed_text
    assert "Был недоступен" not in brief_text
    assert "Все функции" not in detailed_text


@pytest.mark.parametrize("is_brief", [False, True])
def test_proxy_down_buttons_keep_actions_and_styles(is_brief):
    _, keyboard = formatter.format_proxy_down_notification(
        "SellerSix",
        "timeout",
        "13.07.2026",
        "12:00",
        is_brief=is_brief,
    )

    buttons = _buttons(keyboard)
    assert [(button.callback_data, button.style) for button in buttons] == [
        ("ntf_check_proxy:SellerSix", "success"),
        ("ntf_update_proxy:SellerSix", "primary"),
    ] + ([] if is_brief else [("ntf_account:SellerSix", None)])
    assert [len(row) for row in keyboard.inline_keyboard] == (
        [2] if is_brief else [2, 1]
    )


def test_proxy_restored_navigation_is_gray_and_downtime_is_not_shown():
    detailed_text, detailed = formatter.format_proxy_restored_notification(
        "SellerSix",
        7,
        "13.07.2026",
        "12:00",
    )
    brief_text, brief = formatter.format_proxy_restored_notification(
        "SellerSix",
        7,
        "13.07.2026",
        "12:00",
        is_brief=True,
    )

    assert [(button.callback_data, button.style) for button in _buttons(detailed)] == [
        ("ntf_account:SellerSix", None),
    ]
    assert [(button.callback_data, button.style) for button in _buttons(brief)] == [
        ("ntf_account:SellerSix", None),
    ]
    assert "7 мин" not in detailed_text
    assert "Был недоступен" not in detailed_text
    assert "Был недоступен" not in brief_text


def test_detailed_down_notifications_do_not_repeat_long_explanations():
    account_text, _ = formatter.format_account_down_notification(
        "SellerSix", "golden_key истёк", "13.07.2026", "12:00"
    )
    proxy_text, _ = formatter.format_proxy_down_notification(
        "SellerSix", "timeout", "13.07.2026", "12:00"
    )

    assert "Все автоматические функции" not in account_text
    assert "Возможные причины" not in proxy_text
    assert "Причина" not in proxy_text
    assert "FunPay-запросы" not in proxy_text


def test_down_notification_button_labels_are_short():
    _, account_keyboard = formatter.format_account_down_notification(
        "SellerSix", "Ошибка 404", "13.07.2026", "12:00"
    )
    _, proxy_keyboard = formatter.format_proxy_down_notification(
        "SellerSix", "timeout", "13.07.2026", "12:00"
    )

    assert _buttons(account_keyboard)[0].text == "🔄 Переподключить"
    assert [button.text for button in _buttons(proxy_keyboard)[:2]] == [
        "🔄 Проверить",
        "🌐 Обновить",
    ]


@pytest.mark.parametrize("is_brief", [False, True])
def test_proxy_down_notification_shows_human_reason_only_in_brief_mode(is_brief):
    text, _ = formatter.format_proxy_down_notification(
        "SellerSix",
        "SOCKSHTTPSConnectionPool(host='funpay.com'): Read timed out",
        "13.07.2026",
        "12:00",
        is_brief=is_brief,
    )

    assert ("Причина" in text) is is_brief
    assert ("не ответил" in text) is is_brief
    assert "ConnectionPool" not in text
    assert "Read timed out" not in text


@pytest.mark.parametrize("is_brief", [False, True])
def test_account_404_notification_uses_short_reason(is_brief):
    text, _ = formatter.format_account_down_notification(
        "SellerSix", "Ошибка 404", "13.07.2026", "12:00", is_brief=is_brief
    )

    assert "Аккаунт недоступен." in text
    assert "заблокирован" not in text
    assert "удалён" not in text


@pytest.mark.asyncio
async def test_reconnect_checks_db_account_without_running_worker(monkeypatch):
    account = SimpleNamespace(id=7, status=AccountStatus.ERROR)
    checked = SimpleNamespace(id=7, status=AccountStatus.ACTIVE)
    callback = _Callback("ntf_reconnect:SellerSix")
    check = AsyncMock()
    manager = SimpleNamespace(restart_account=Mock())

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", AsyncMock(return_value=account))
    monkeypatch.setattr(accounts_handler, "_check_account", check)
    monkeypatch.setattr(
        callbacks.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=checked),
    )

    await callbacks.handle_reconnect(
        callback,
        AsyncMock(),
        AsyncMock(),
        worker_manager=manager,
    )

    assert check.await_count == 1
    assert check.await_args.args[0].data == "check_account:7"
    manager.restart_account.assert_called_once_with(7)
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_update_key_opens_direct_key_input(monkeypatch):
    account = SimpleNamespace(id=8)
    callback = _Callback("ntf_update_key:SellerSix")
    start_change_key = AsyncMock()

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", AsyncMock(return_value=account))
    monkeypatch.setattr(accounts_handler, "_start_change_key", start_change_key)

    await callbacks.handle_update_key(callback, AsyncMock(), AsyncMock())

    assert start_change_key.await_count == 1
    assert start_change_key.await_args.args[0].data == "change_key:8"
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_account_button_opens_bot_account_card(monkeypatch):
    account = SimpleNamespace(id=9)
    callback = _Callback("ntf_account:SellerSix")
    show_account = AsyncMock()

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", AsyncMock(return_value=account))
    monkeypatch.setattr(accounts_handler, "_show_account_card", show_account)

    await callbacks.handle_account_details(callback, AsyncMock(), AsyncMock())

    assert show_account.await_count == 1
    assert show_account.await_args.args[0].data == "account:9"
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_check_proxy_uses_existing_account_action(monkeypatch):
    account = SimpleNamespace(id=10)
    callback = _Callback("ntf_check_proxy:SellerSix")
    check_proxy = AsyncMock()
    manager = SimpleNamespace()

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", AsyncMock(return_value=account))
    monkeypatch.setattr(accounts_handler, "_check_proxy_only", check_proxy)

    await callbacks.handle_check_proxy(
        callback,
        AsyncMock(),
        AsyncMock(),
        worker_manager=manager,
    )

    assert check_proxy.await_count == 1
    assert check_proxy.await_args.args[0].data == "check_proxy:10"
    assert check_proxy.await_args.args[3] is manager
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_update_proxy_opens_direct_proxy_input(monkeypatch):
    account = SimpleNamespace(id=11)
    callback = _Callback("ntf_update_proxy:SellerSix")
    start_edit_proxy = AsyncMock()

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", AsyncMock(return_value=account))
    monkeypatch.setattr(accounts_handler, "_start_edit_proxy", start_edit_proxy)

    await callbacks.handle_update_proxy(callback, AsyncMock(), AsyncMock())

    assert start_edit_proxy.await_count == 1
    assert start_edit_proxy.await_args.args[0].data == "edit_proxy:11"
    callback.answer.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("handler", "callback_data", "account_handler_name"),
    [
        (callbacks.handle_reconnect, "ntf_reconnect:foreign", "_check_account"),
        (callbacks.handle_update_key, "ntf_update_key:foreign", "_start_change_key"),
        (callbacks.handle_account_details, "ntf_account:foreign", "_show_account_card"),
        (callbacks.handle_check_proxy, "ntf_check_proxy:foreign", "_check_proxy_only"),
        (callbacks.handle_update_proxy, "ntf_update_proxy:foreign", "_start_edit_proxy"),
    ],
)
@pytest.mark.asyncio
async def test_notification_account_actions_reject_foreign_owner(
    monkeypatch,
    handler,
    callback_data,
    account_handler_name,
):
    callback = _Callback(callback_data)
    lookup = AsyncMock(return_value=None)
    account_handler = AsyncMock()

    monkeypatch.setattr(callbacks, "_get_db_account_by_name", lookup)
    monkeypatch.setattr(accounts_handler, account_handler_name, account_handler)

    await handler(callback, AsyncMock(), AsyncMock())

    lookup.assert_awaited_once_with(1000000001, "foreign")
    account_handler.assert_not_awaited()
    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_proxy_recovery_sends_proxy_restored_event(monkeypatch):
    proxy_formatter = Mock(return_value=("text", None))
    account_formatter = Mock(return_value=("wrong", None))
    send = AsyncMock()

    monkeypatch.setattr(session_refresher, "format_proxy_restored_notification", proxy_formatter)
    monkeypatch.setattr(session_refresher, "format_account_restored_notification", account_formatter)
    monkeypatch.setattr(session_refresher, "send_notification", send)

    await session_refresher._send_restored_notification(
        AsyncMock(),
        1000000001,
        12,
        "SellerSix",
        proxy_was_down=True,
        proxy_down_since=None,
    )

    assert proxy_formatter.call_count == 2
    account_formatter.assert_not_called()
    assert send.await_args.args[3] == "proxy_restored"


@pytest.mark.asyncio
async def test_proxy_recovery_transition_sends_once(async_session, monkeypatch):
    async with async_session() as session:
        session.add(User(id=1000000001, username="owner"))
        session.add(FunPayAccount(
            id=12,
            user_id=1000000001,
            username="SellerSix",
            golden_key_encrypted="key",
            proxy_encrypted="proxy",
            status=AccountStatus.ERROR,
        ))
        session.add(WorkerState(
            account_id=12,
            proxy_was_down=True,
            proxy_down_since=datetime.now(timezone.utc) - timedelta(minutes=8),
        ))
        await session.commit()

    restored = AsyncMock()
    manager = SimpleNamespace(bot=AsyncMock(), restart_account=Mock())

    monkeypatch.setattr(session_refresher, "get_session", async_session)
    check_account = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(
        session_refresher.AccountService,
        "check_account",
        check_account,
    )
    monkeypatch.setattr(session_refresher, "_send_restored_notification", restored)

    await session_refresher._check_error_accounts(manager, threading.Event())
    await session_refresher._check_error_accounts(manager, threading.Event())

    restored.assert_awaited_once()
    check_account.assert_awaited_once_with(12, 1000000001, activate_on_success=False)
    assert restored.await_args.kwargs["proxy_was_down"] is True
    manager.restart_account.assert_called_once_with(12)

    async with async_session() as session:
        account = await session.get(FunPayAccount, 12)
        result = await session.execute(
            select(WorkerState).where(WorkerState.account_id == 12)
        )
        worker_state = result.scalar_one()
        assert account.status == AccountStatus.ACTIVE
        assert worker_state.proxy_was_down is False
        assert worker_state.proxy_down_since is None


@pytest.mark.asyncio
async def test_recovery_is_not_announced_when_workers_fail_to_start(
    async_session,
    monkeypatch,
):
    async with async_session() as session:
        session.add(User(id=1000000002, username="owner2"))
        session.add(FunPayAccount(
            id=13,
            user_id=1000000002,
            username="recovery-test",
            golden_key_encrypted="key",
            status=AccountStatus.ERROR,
        ))
        session.add(WorkerState(account_id=13, is_running=False))
        await session.commit()

    restored = AsyncMock()
    manager = SimpleNamespace(
        bot=AsyncMock(),
        account_workers_running=Mock(return_value=False),
        restart_account=Mock(return_value=False),
    )
    monkeypatch.setattr(session_refresher, "get_session", async_session)
    monkeypatch.setattr(
        session_refresher.AccountService,
        "check_account",
        AsyncMock(return_value={"success": True}),
    )
    monkeypatch.setattr(session_refresher, "_send_restored_notification", restored)

    await session_refresher._check_error_accounts(manager, threading.Event())

    restored.assert_not_awaited()
    manager.restart_account.assert_called_once_with(13)
    async with async_session() as session:
        account = await session.get(FunPayAccount, 13)
        assert account.status == AccountStatus.ERROR
        assert "автоматика" in account.status_message
