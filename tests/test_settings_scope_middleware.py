from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram.middlewares import settings_scope


class _Callback:
    def __init__(self, data: str, user_id: int = 100) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.answer = AsyncMock()


class _Message:
    def __init__(self, user_id: int = 100) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.answer = AsyncMock()


def _available_account(account_id: int = 10) -> SimpleNamespace:
    return SimpleNamespace(id=account_id)


@pytest.mark.asyncio
async def test_callback_rejects_foreign_account_and_clears_state(monkeypatch):
    callback = _Callback("set_ad:menu:10")
    state = SimpleNamespace(clear=AsyncMock())
    handler = AsyncMock()

    monkeypatch.setattr(settings_scope, "CallbackQuery", _Callback)
    monkeypatch.setattr(
        settings_scope.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=None),
    )

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        callback,
        {"state": state},
    )

    assert result is None
    state.clear.assert_awaited_once()
    handler.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Этот аккаунт недоступен или принадлежит другому пользователю.",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_callback_rejects_object_from_another_account(monkeypatch):
    callback = _Callback("set_ad:del_product:10:777")
    state = SimpleNamespace(clear=AsyncMock())
    handler = AsyncMock()

    monkeypatch.setattr(settings_scope, "CallbackQuery", _Callback)
    monkeypatch.setattr(
        settings_scope.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=_available_account()),
    )
    monkeypatch.setattr(
        settings_scope,
        "settings_account_is_available",
        lambda _account: True,
    )
    monkeypatch.setattr(
        settings_scope,
        "_object_belongs_to_account",
        AsyncMock(return_value=False),
    )

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        callback,
        {"state": state},
    )

    assert result is None
    state.clear.assert_awaited_once()
    handler.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Этот элемент больше недоступен.",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_callback_clears_state_bound_to_another_account(monkeypatch):
    callback = _Callback("set_ad:menu:10")
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"account_id": 11}),
        clear=AsyncMock(),
    )
    handler = AsyncMock(return_value="handled")
    data = {"state": state}

    monkeypatch.setattr(settings_scope, "CallbackQuery", _Callback)
    monkeypatch.setattr(
        settings_scope.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=_available_account()),
    )
    monkeypatch.setattr(
        settings_scope,
        "settings_account_is_available",
        lambda _account: True,
    )
    monkeypatch.setattr(
        settings_scope,
        "_object_belongs_to_account",
        AsyncMock(return_value=True),
    )

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        callback,
        data,
    )

    assert result == "handled"
    state.clear.assert_awaited_once()
    handler.assert_awaited_once_with(callback, data)
    assert data["settings_account_id"] == 10
    assert data["settings_account"].id == 10


@pytest.mark.asyncio
async def test_message_rejects_state_for_foreign_account(monkeypatch):
    message = _Message()
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"account_id": 10}),
        clear=AsyncMock(),
    )
    handler = AsyncMock()

    monkeypatch.setattr(settings_scope, "Message", _Message)
    monkeypatch.setattr(
        settings_scope.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=None),
    )

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        message,
        {"state": state},
    )

    assert result is None
    state.clear.assert_awaited_once()
    handler.assert_not_awaited()
    message.answer.assert_awaited_once_with(
        "Этот аккаунт недоступен или принадлежит другому пользователю."
    )


@pytest.mark.asyncio
async def test_callback_without_account_id_is_not_intercepted(monkeypatch):
    callback = _Callback("settings:main")
    handler = AsyncMock(return_value="handled")
    data = {}

    monkeypatch.setattr(settings_scope, "CallbackQuery", _Callback)

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        callback,
        data,
    )

    assert result == "handled"
    handler.assert_awaited_once_with(callback, data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "callback_data",
    [
        "ntf_templates_chat:123456789",
        "ntf_history_chat:123456789",
        "ntf_send_tmpl_chat:123456789:77",
    ],
)
async def test_notification_callbacks_do_not_treat_chat_id_as_account_id(
    monkeypatch,
    callback_data,
):
    callback = _Callback(callback_data)
    handler = AsyncMock(return_value="handled")
    data = {}
    account_lookup = AsyncMock(
        side_effect=AssertionError("notification callback must bypass settings scope")
    )

    monkeypatch.setattr(settings_scope, "CallbackQuery", _Callback)
    monkeypatch.setattr(
        settings_scope.AccountService,
        "get_account_by_id",
        account_lookup,
    )

    result = await settings_scope.SettingsScopeMiddleware()(
        handler,
        callback,
        data,
    )

    assert result == "handled"
    handler.assert_awaited_once_with(callback, data)
    account_lookup.assert_not_awaited()
    callback.answer.assert_not_awaited()
