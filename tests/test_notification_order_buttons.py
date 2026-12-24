from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram.handlers import notification_callbacks


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ["ORDER-1", "7:ORDER-1"])
async def test_refund_prompt_has_colored_buttons_and_dedicated_cancel(payload):
    callback = _callback(f"ntf_refund:{payload}")
    bot = SimpleNamespace(send_message=AsyncMock())
    await notification_callbacks.handle_refund(callback, bot)
    sent = bot.send_message.await_args
    assert "Действительно ли вы хотите сделать возврат средств по заказу" in sent.args[1]
    assert '<a href="https://funpay.com/orders/ORDER-1/">#ORDER-1</a>?' in sent.args[1]
    assert len(sent.kwargs["reply_markup"].inline_keyboard) == 1
    confirm, cancel = sent.kwargs["reply_markup"].inline_keyboard[0]
    assert (confirm.text, cancel.text) == ("✅ Подтвердить", "❌ Отмена")
    assert confirm.callback_data == f"ntf_refund_confirm:{payload}"
    assert confirm.style == "success"
    assert cancel.callback_data == f"ntf_refund_cancel:{payload}"
    assert cancel.style == "danger"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("payload", ["ORDER-1", "7:ORDER-1"])
async def test_refund_cancel_only_deletes_prompt(monkeypatch, legacy, payload):
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    lookup = AsyncMock()
    refund = AsyncMock()
    monkeypatch.setattr(notification_callbacks, "_get_account_by_order", lookup)
    monkeypatch.setattr(notification_callbacks, "handle_refund_confirm", refund)
    prefix = "ntf_order" if legacy else "ntf_refund_cancel"
    callback = _callback(f"{prefix}:{payload}")
    callback.message.message_id = 987
    callback.message.reply_markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да, вернуть", callback_data=f"ntf_refund_confirm:{payload}"),
        InlineKeyboardButton(text="Отмена", callback_data=callback.data),
    ]])
    bot = SimpleNamespace(delete_message=AsyncMock(), send_message=AsyncMock())
    handler = notification_callbacks.handle_order_details if legacy else notification_callbacks.handle_refund_cancel
    await handler(callback, bot)
    bot.delete_message.assert_awaited_once_with(200, 987)
    callback.answer.assert_awaited_once_with()
    bot.send_message.assert_not_awaited()
    lookup.assert_not_awaited()
    refund.assert_not_awaited()


@pytest.mark.asyncio
async def test_regular_order_button_still_opens_order(monkeypatch):
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(notification_callbacks, "_get_account_by_order", lookup)
    callback = _callback("ntf_order:ORDER-1")
    bot = SimpleNamespace(delete_message=AsyncMock())
    await notification_callbacks.handle_order_details(callback, bot)
    lookup.assert_awaited_once()
    bot.delete_message.assert_not_awaited()


@pytest.fixture(autouse=True)
def _clear_history_runtime_state():
    notification_callbacks._history_request_versions.clear()
    notification_callbacks._history_message_groups.clear()
    yield
    notification_callbacks._history_request_versions.clear()
    notification_callbacks._history_message_groups.clear()


def _callback(data: str):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=100),
        message=SimpleNamespace(chat=SimpleNamespace(id=200)),
        answer=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_long_chat_history_is_split_without_breaking_html(monkeypatch):
    long_message = "Текст <заказа> & данные " * 700
    fp_account = SimpleNamespace(
        id=99,
        get_chat_history=lambda _chat_id: {
            "interlocutor_username": "buyer",
            "messages": [
                {
                    "author_id": 123,
                    "author_name": "buyer",
                    "time": "15:45",
                    "text": long_message,
                    "html": "",
                }
            ],
        },
    )
    monkeypatch.setattr(
        notification_callbacks,
        "_get_account_by_order",
        AsyncMock(return_value=(7, fp_account, "chat-1")),
    )

    async def direct_call(function, *args):
        return function(*args)

    monkeypatch.setattr(notification_callbacks.asyncio, "to_thread", direct_call)
    callback = _callback("ntf_history:ORDER-1")
    bot = SimpleNamespace(send_message=AsyncMock(), delete_message=AsyncMock())

    await notification_callbacks.handle_history(
        callback,
        bot,
        worker_manager=SimpleNamespace(),
    )

    calls = bot.send_message.await_args_list
    assert len(calls) > 1
    for call in calls:
        sent_text = call.args[1]
        assert len(sent_text) <= notification_callbacks._HISTORY_MESSAGE_LIMIT
        assert sent_text.count("<code>") == sent_text.count("</code>")
        assert sent_text.startswith("📜 <b>История чата")
    assert all(call.kwargs["reply_markup"] is not None for call in calls)
    for call in calls:
        close_button = call.kwargs["reply_markup"].inline_keyboard[0][0]
        assert close_button.text == "❌ Закрыть"
        assert close_button.style == "danger"
        assert close_button.callback_data.startswith("ntf_close_history:100:")
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_chat_notification_history_uses_same_safe_renderer(monkeypatch):
    long_message = "Сообщение <из чата> & данные " * 500
    fp_account = SimpleNamespace(
        id=99,
        get_chat_history=lambda _chat_id: {
            "interlocutor_username": "buyer",
            "messages": [
                {
                    "author_id": 123,
                    "author_name": "buyer <name>",
                    "time": "15:45",
                    "text": long_message,
                    "html": "",
                }
            ],
        },
    )

    async def direct_call(function, *args):
        return function(*args)

    account_lookup = AsyncMock(return_value=(7, fp_account))
    monkeypatch.setattr(
        notification_callbacks,
        "_get_account_by_chat",
        account_lookup,
    )
    monkeypatch.setattr(notification_callbacks.asyncio, "to_thread", direct_call)
    callback = _callback("ntf_history_chat:7:chat-1")
    bot = SimpleNamespace(send_message=AsyncMock(), delete_message=AsyncMock())
    worker_manager = SimpleNamespace(
        _account_workers={7: {"fp_account": fp_account}},
    )

    await notification_callbacks.handle_history_chat(
        callback,
        bot,
        worker_manager=worker_manager,
    )

    calls = bot.send_message.await_args_list
    assert len(calls) > 1
    assert any("buyer &lt;name&gt;" in call.args[1] for call in calls)
    for call in calls:
        sent_text = call.args[1]
        assert len(sent_text) <= notification_callbacks._HISTORY_MESSAGE_LIMIT
        assert sent_text.count("<code>") == sent_text.count("</code>")
        close_button = call.kwargs["reply_markup"].inline_keyboard[0][0]
        assert close_button.style == "danger"
    account_lookup.assert_awaited_once_with(worker_manager, 100, "chat-1", 7)
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_stale_history_request_does_not_send_messages():
    callback = _callback("ntf_history:ORDER-1")
    bot = SimpleNamespace(send_message=AsyncMock(), delete_message=AsyncMock())
    old_version = notification_callbacks._begin_history_request(100)
    notification_callbacks._begin_history_request(100)

    await notification_callbacks._send_history_parts(
        callback,
        bot,
        ["📜 <b>История</b>"],
        old_version,
    )

    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_refund_removes_prompt_and_success_note(monkeypatch):
    from contextlib import asynccontextmanager

    order_log = SimpleNamespace(account_id=7, status="paid")
    result = SimpleNamespace(scalar_one_or_none=lambda: order_log)

    @asynccontextmanager
    async def fake_session():
        yield SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())

    refunds = []
    monkeypatch.setattr(notification_callbacks, "get_session", fake_session)
    monkeypatch.setattr(notification_callbacks, "_get_account_by_id",
                        lambda manager, account_id: SimpleNamespace(refund=refunds.append))
    scheduled = []
    monkeypatch.setattr(notification_callbacks, "delete_later",
                        lambda bot, chat_id, message_id: scheduled.append((chat_id, message_id)))
    callback = _callback("ntf_refund_confirm:7:ORDER-1")
    callback.message.message_id = 555
    bot = SimpleNamespace(
        delete_message=AsyncMock(),
        send_message=AsyncMock(return_value=SimpleNamespace(chat=SimpleNamespace(id=200), message_id=556)),
        edit_message_text=AsyncMock(),
    )

    await notification_callbacks.handle_refund_confirm(callback, bot)

    assert refunds == ["ORDER-1"]
    bot.delete_message.assert_awaited_once_with(200, 555)
    assert "возвращены" in bot.send_message.await_args.args[1]
    assert scheduled == [(200, 556)]
    assert order_log.status == "refunded"
