import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from telegram.handlers import accounts as accounts_handler
from telegram.states import AccountSG, StateData


@pytest.fixture(autouse=True)
def _free_proxy(monkeypatch):
    monkeypatch.setattr(
        accounts_handler.AccountService, "ensure_proxy_is_free", AsyncMock(return_value=None),
    )


@pytest.mark.asyncio
async def test_first_account_step_accepts_key_before_proxy(monkeypatch):
    message = SimpleNamespace(
        text="working-golden-key",
        from_user=SimpleNamespace(id=123),
        chat=SimpleNamespace(id=123),
        message_id=50,
    )
    bot = SimpleNamespace(
        delete_message=AsyncMock(),
        edit_message_text=AsyncMock(),
        send_message=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"prompt_msg_id": 40}),
        set_state=AsyncMock(),
        update_data=AsyncMock(),
    )
    validate = Mock(side_effect=AssertionError("Key must not be checked without proxy"))

    monkeypatch.setattr(accounts_handler.AccountService, "validate_golden_key", validate)
    monkeypatch.setattr(accounts_handler, "get_strings", lambda _user_id: SimpleNamespace())
    monkeypatch.setattr(
        accounts_handler.AccountKeyboards,
        "add_account_proxy_step",
        lambda **_kwargs: None,
    )

    await accounts_handler._process_golden_key(message, bot, state)

    validate.assert_not_called()
    state.set_state.assert_awaited_once_with(AccountSG.waiting_proxy)
    saved = state.update_data.await_args.kwargs
    assert saved[StateData.GOLDEN_KEY] == "working-golden-key"
    assert saved["prompt_msg_id"] == 40
    shown_text = bot.edit_message_text.await_args.args[0]
    assert "Шаг 2 из 2" in shown_text
    assert "· Прокси" in shown_text


@pytest.mark.asyncio
async def test_proxy_step_hides_technical_connection_error(monkeypatch):
    message = SimpleNamespace(
        text="127.0.0.1:8000:user:password",
        message_id=20,
        chat=SimpleNamespace(id=55),
        from_user=SimpleNamespace(id=55),
    )
    bot = SimpleNamespace(
        delete_message=AsyncMock(),
        edit_message_text=AsyncMock(),
        send_message=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            StateData.GOLDEN_KEY: "secret",
            "prompt_msg_id": 10,
        }),
        clear=AsyncMock(),
    )
    validate = Mock(return_value={
        "success": False,
        "error": "HTTPConnectionPool(host='funpay.com'): Read timed out",
    })
    monkeypatch.setattr(accounts_handler.AccountService, "validate_golden_key", validate)
    monkeypatch.setattr(
        accounts_handler,
        "get_strings",
        lambda _user_id: SimpleNamespace(),
    )
    monkeypatch.setattr(
        accounts_handler.AccountKeyboards,
        "add_account_proxy_error",
        lambda **_kwargs: None,
    )

    await accounts_handler._process_proxy(message, bot, state)

    assert bot.edit_message_text.await_args_list[0].args[0] == (
        accounts_handler.LOADING_EMOJI
    )
    rendered = bot.edit_message_text.await_args_list[-1].args[0]
    assert "FunPay не ответил вовремя через подключённый прокси" in rendered
    assert "ConnectionPool" not in rendered
    assert "Read timed out" not in rendered


@pytest.mark.asyncio
async def test_proxy_step_asks_for_a_new_key_when_funpay_rejects_login(monkeypatch):
    message = SimpleNamespace(
        text="proxy.example:8000:user:password",
        message_id=20,
        chat=SimpleNamespace(id=55),
        from_user=SimpleNamespace(id=55),
    )
    bot = SimpleNamespace(delete_message=AsyncMock(), edit_message_text=AsyncMock())
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={StateData.GOLDEN_KEY: "old-key", "prompt_msg_id": 10}),
        update_data=AsyncMock(),
        set_state=AsyncMock(),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService, "validate_golden_key",
        Mock(return_value={"success": False, "transport_ok": True, "error_code": "funpay_auth"}),
    )
    add_account = AsyncMock()
    monkeypatch.setattr(accounts_handler.AccountService, "add_account", add_account)

    await accounts_handler._process_proxy(message, bot, state)

    state.set_state.assert_awaited_once_with(AccountSG.waiting_golden_key)
    assert "Отправьте новый Golden Key." in bot.edit_message_text.await_args.args[0]
    add_account.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_screen_returns_when_validation_keeps_waiting():
    pending = asyncio.Event()

    result = await accounts_handler._await_connection_check(pending.wait(), deadline=0.01)

    assert result == {"success": False, "error_code": "validation_timeout"}


def test_account_connection_screens_use_the_shared_design():
    key_prompt = accounts_handler._add_account_key_prompt()
    proxy_prompt = accounts_handler._add_account_proxy_prompt()
    success = accounts_handler._add_account_success_text(
        '<a href="https://funpay.com/users/1/">seller</a>',
        "••••••••",
    )

    assert "<b>Подключение аккаунта</b>" in key_prompt
    assert "<b>Шаг 1 из 2 · Golden Key</b>" in key_prompt
    assert "Cookie-Editor" in key_prompt
    assert key_prompt.count(accounts_handler._ACCOUNT_DIVIDER) == 2

    assert "<b>Шаг 2 из 2 · Прокси</b>" in proxy_prompt
    assert "HTTP и SOCKS5" in proxy_prompt
    assert "ip:port:login:password" in proxy_prompt
    assert "личный прокси" not in proxy_prompt
    assert "Пример:" not in proxy_prompt
    assert proxy_prompt.count(accounts_handler._ACCOUNT_DIVIDER) == 2

    assert "<b>Аккаунт подключён</b>" in success
    assert "seller" in success
    assert "Module уже может работать" not in success
    assert success.count(accounts_handler._ACCOUNT_DIVIDER) == 1


def test_proxy_error_keyboard_has_restart_and_cancel_rows():
    strings = SimpleNamespace(
        acc_retry_btn="🔄 Начать заново",
        btn_cancel="‹ Отмена",
    )

    rows = accounts_handler.AccountKeyboards.add_account_proxy_error(
        s=strings,
    ).inline_keyboard

    assert len(rows) == 2
    assert rows[0][0].callback_data == accounts_handler.AccountKeyboards.PREFIX_ADD
    assert rows[1][0].callback_data == accounts_handler.AccountKeyboards.PREFIX_CANCEL
    assert rows[1][0].style == "danger"


def test_account_add_cancel_buttons_are_red():
    strings = SimpleNamespace(
        acc_retry_btn="🔄 Начать заново",
        btn_cancel="‹ Отмена",
    )

    direct = accounts_handler.AccountKeyboards.add_account_cancel(s=strings)
    connection = accounts_handler.AccountKeyboards.connection_error(s=strings)

    assert direct.inline_keyboard[0][0].style == "danger"
    assert connection.inline_keyboard[0][1].style == "danger"


@pytest.mark.asyncio
async def test_cancel_account_add_opens_accounts_list_directly(monkeypatch):
    back_to_accounts = AsyncMock()
    reveal_main_menu = AsyncMock()
    monkeypatch.setattr(
        accounts_handler,
        "_back_to_accounts_list",
        back_to_accounts,
    )
    monkeypatch.setattr(
        accounts_handler,
        "reveal_main_menu",
        reveal_main_menu,
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(),
    )
    state = SimpleNamespace(clear=AsyncMock())
    bot = SimpleNamespace()

    await accounts_handler._cancel_action(callback, bot, state)

    state.clear.assert_awaited_once()
    back_to_accounts.assert_awaited_once_with(callback, bot, state)
    reveal_main_menu.assert_awaited_once_with(callback.message, 123)


@pytest.mark.asyncio
async def test_accounts_list_after_cancel_contains_account_and_connect_buttons(monkeypatch):
    strings = SimpleNamespace(
        acc_empty="Аккаунты не подключены",
        acc_list_title_one="👤 <b>Мои аккаунты</b>",
        acc_list_title_many="👤 <b>Мои аккаунты</b>",
        acc_add_btn="➕ Подключить аккаунт",
    )
    account = SimpleNamespace(
        id=7,
        username="seller",
        status=accounts_handler.AccountStatus.ACTIVE,
    )
    message = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=message,
    )
    state = SimpleNamespace(clear=AsyncMock())
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_user_accounts",
        AsyncMock(return_value=[account]),
    )
    monkeypatch.setattr(accounts_handler, "get_strings", lambda _user_id: strings)

    await accounts_handler._back_to_accounts_list(
        callback,
        SimpleNamespace(),
        state,
    )

    message.edit_text.assert_awaited_once()
    assert message.edit_text.await_args.args[0] == strings.acc_list_title_one
    keyboard = message.edit_text.await_args.kwargs["reply_markup"]
    assert [row[0].text for row in keyboard.inline_keyboard] == [
        "seller",
        strings.acc_add_btn,
    ]


def test_proxy_step_offers_blue_buy_proxy_link_above_cancel():
    from telegram.keyboards.inline import AccountKeyboards
    from telegram.locales import en, ru, uk

    rows = AccountKeyboards.add_account_proxy_step(s=ru).inline_keyboard

    assert len(rows) == 2
    buy = rows[0][0]
    assert buy.text == "🛒 Купить прокси"
    assert buy.url == "https://proxy6.net/ru/"
    assert buy.style == "primary"
    assert rows[1][0].callback_data == AccountKeyboards.PREFIX_CANCEL
    assert rows[1][0].style == "danger"
    assert en.acc_buy_proxy_btn and uk.acc_buy_proxy_btn
