from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram.handlers import notification_callbacks


def _message(*, text="hello", photo=None):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=100),
        chat=SimpleNamespace(id=500),
        message_id=600,
        text=text,
        photo=photo or [],
    )
    message.answer = AsyncMock(
        return_value=SimpleNamespace(
            chat=SimpleNamespace(id=500),
            message_id=601,
        )
    )
    return message


def _state():
    state = SimpleNamespace(
        get_data=AsyncMock(
            return_value={
                "account_id": 1,
                "chat_id": "buyer-chat",
                "prompt_message_id": 700,
            }
        ),
        clear=AsyncMock(),
    )
    return state


@pytest.mark.asyncio
async def test_buyer_reply_rejects_account_owned_by_another_user(monkeypatch):
    message = _message()
    state = _state()
    monkeypatch.setattr(
        notification_callbacks.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=None),
    )
    lookup = MagicMock()
    monkeypatch.setattr(notification_callbacks, "_get_account_by_id", lookup)

    await notification_callbacks.handle_reply_text(
        message,
        AsyncMock(),
        state,
        worker_manager=SimpleNamespace(),
    )

    lookup.assert_not_called()
    state.clear.assert_awaited_once()
    assert "Аккаунт больше недоступен" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_buyer_reply_sends_only_through_selected_owned_account(
    monkeypatch,
):
    message = _message(text="message for buyer")
    state = _state()
    fp_account = SimpleNamespace(
        send_message=MagicMock(return_value={"success": True}),
    )
    monkeypatch.setattr(
        notification_callbacks.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=1)),
    )
    monkeypatch.setattr(
        notification_callbacks,
        "_get_account_by_id",
        lambda _manager, account_id: fp_account if account_id == 1 else None,
    )

    async def run_sync(function, *args):
        return function(*args)

    monkeypatch.setattr(notification_callbacks.asyncio, "to_thread", run_sync)

    def discard_task(coroutine):
        coroutine.close()
        return SimpleNamespace()

    monkeypatch.setattr(
        notification_callbacks.asyncio,
        "create_task",
        discard_task,
    )
    bot = SimpleNamespace(delete_message=AsyncMock())

    await notification_callbacks.handle_reply_text(
        message,
        bot,
        state,
        worker_manager=SimpleNamespace(),
    )

    fp_account.send_message.assert_called_once_with(
        "buyer-chat",
        "message for buyer",
    )
    state.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_buyer_reply_rejects_oversized_message_before_account_lookup(monkeypatch):
    message = _message(text="x" * 1001)
    state = _state()
    account_lookup = AsyncMock()
    monkeypatch.setattr(
        notification_callbacks.AccountService,
        "get_account_by_id",
        account_lookup,
    )

    await notification_callbacks.handle_reply_text(
        message,
        AsyncMock(),
        state,
        worker_manager=SimpleNamespace(),
    )

    account_lookup.assert_not_awaited()
    assert "Символов: 1001" in message.answer.await_args.args[0]
    state.clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_buyer_reply_photo_hides_internal_delivery_error(monkeypatch):
    message = _message(photo=[SimpleNamespace(file_id="photo-1")])
    state = _state()
    fp_account = SimpleNamespace(
        send_image=MagicMock(side_effect=RuntimeError("secret transport error")),
    )
    monkeypatch.setattr(
        notification_callbacks.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=SimpleNamespace(id=1)),
    )
    monkeypatch.setattr(
        notification_callbacks,
        "_get_account_by_id",
        lambda *_args: fp_account,
    )

    async def run_sync(function, *args):
        return function(*args)

    monkeypatch.setattr(notification_callbacks.asyncio, "to_thread", run_sync)
    bot = SimpleNamespace(
        get_file=AsyncMock(
            return_value=SimpleNamespace(file_path="remote/photo")
        ),
        download_file=AsyncMock(return_value=b"image"),
    )

    await notification_callbacks.handle_reply_photo(
        message,
        bot,
        state,
        worker_manager=SimpleNamespace(),
    )

    answer = message.answer.await_args.args[0]
    assert "Не удалось отправить изображение" in answer
    assert "secret transport error" not in answer
    state.clear.assert_awaited_once()
