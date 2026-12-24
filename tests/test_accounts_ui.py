from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from database.models import AccountStatus
from telegram.handlers import accounts as accounts_handler
from telegram.keyboards.inline import AccountKeyboards
from telegram.locales import en, ru, uk


def _account(account_id: int, status: AccountStatus, *, has_proxy: bool = True):
    return SimpleNamespace(
        id=account_id,
        username=f"account-{account_id}",
        status=status,
        proxy_encrypted="encrypted-proxy" if has_proxy else None,
    )


def test_accounts_list_uses_status_colors_without_status_emojis():
    accounts = [
        _account(1, AccountStatus.ACTIVE),
        _account(2, AccountStatus.WARNING),
        _account(3, AccountStatus.ERROR),
        _account(4, AccountStatus.PAUSED),
    ]

    markup = AccountKeyboards.accounts_list(accounts, s=ru)

    assert [len(row) for row in markup.inline_keyboard] == [1, 1, 1, 1, 1]
    assert [row[0].style for row in markup.inline_keyboard] == [
        "success",
        "primary",
        "danger",
        "primary",
        None,
    ]
    assert [row[0].text for row in markup.inline_keyboard[:-1]] == [
        "account-1",
        "account-2",
        "account-3",
        "account-4",
    ]
    assert markup.inline_keyboard[-1][0].text == ru.acc_add_btn


def test_empty_accounts_screen_has_updated_copy_and_green_connect_button():
    markup = AccountKeyboards.accounts_list([], s=ru)

    assert "Добавьте свой аккаунт" in ru.acc_empty
    assert "свой первый аккаунт" not in ru.acc_empty
    assert "👇" not in ru.acc_empty
    assert len(markup.inline_keyboard) == 1
    assert markup.inline_keyboard[0][0].text == ru.acc_add_btn
    assert markup.inline_keyboard[0][0].style == "success"


def test_connect_account_button_is_gray_when_an_account_exists():
    markup = AccountKeyboards.accounts_list(
        [_account(1, AccountStatus.ACTIVE)],
        s=ru,
    )

    assert markup.inline_keyboard[-1][0].text == ru.acc_add_btn
    assert markup.inline_keyboard[-1][0].style is None


def test_account_card_groups_related_actions_and_keeps_back_gray():
    account = _account(42, AccountStatus.ACTIVE)

    markup = AccountKeyboards.account_card(account, data_hidden=True, s=ru)

    assert [len(row) for row in markup.inline_keyboard] == [2, 1, 1, 2, 1]
    assert [button.style for button in markup.inline_keyboard[0]] == ["primary", "primary"]
    assert [button.text for button in markup.inline_keyboard[0]] == [
        ru.acc_change_key_btn,
        ru.acc_change_proxy_btn,
    ]
    assert markup.inline_keyboard[1][0].style == "primary"
    assert markup.inline_keyboard[2][0].text == ru.acc_show_proxy_btn
    assert markup.inline_keyboard[2][0].callback_data == "toggle_data:42:1:account"
    assert [button.style for button in markup.inline_keyboard[3]] == ["danger", "danger"]
    assert markup.inline_keyboard[4][0].style is None


def test_paused_account_resume_is_success_action():
    markup = AccountKeyboards.account_card(
        _account(42, AccountStatus.PAUSED),
        data_hidden=True,
        s=ru,
    )

    resume = markup.inline_keyboard[3][0]
    assert resume.style == "success"
    assert resume.callback_data == "resume_account:42"


def test_account_connected_navigation_is_gray():
    markup = AccountKeyboards.account_connected(42, s=ru)

    assert markup.inline_keyboard[0][0].style is None


def test_pause_confirmation_uses_explicit_pause_action():
    markup = AccountKeyboards.pause_confirm(42, s=ru)

    assert markup.inline_keyboard[0][0].callback_data == "confirm_pause:42"
    assert markup.inline_keyboard[0][0].text == "⏸ Приостановить"


def test_account_check_result_has_retry_and_back_actions():
    markup = AccountKeyboards.check_result(42, s=ru)

    assert [len(row) for row in markup.inline_keyboard] == [1, 1]
    assert markup.inline_keyboard[0][0].text == "🔄 Проверить снова"
    assert markup.inline_keyboard[0][0].callback_data == "check_account:42"
    assert markup.inline_keyboard[0][0].style == "primary"
    assert markup.inline_keyboard[1][0].callback_data == "back_to_account:42"
    assert markup.inline_keyboard[1][0].style is None


def test_accounts_list_text_uses_plural_title():
    accounts = [
        _account(1, AccountStatus.ACTIVE),
        _account(2, AccountStatus.WARNING),
        _account(3, AccountStatus.ERROR),
        _account(4, AccountStatus.PAUSED),
    ]

    text = accounts_handler._accounts_list_text(accounts, ru)

    assert text == "👤 <b>Мои аккаунты</b>"
    assert "Работают" not in text
    assert "Требуют внимания" not in text
    assert "Приостановлены" not in text


@pytest.mark.parametrize(
    ("strings", "title"),
    [
        (ru, "Мои аккаунты"),
        (en, "My accounts"),
        (uk, "Мої акаунти"),
    ],
)
def test_accounts_list_text_uses_one_stable_title(strings, title):
    assert title in accounts_handler._accounts_list_text(
        [_account(1, AccountStatus.ACTIVE)], strings
    )
    assert title in accounts_handler._accounts_list_text(
        [_account(1, AccountStatus.ACTIVE), _account(2, AccountStatus.ACTIVE)], strings
    )


@pytest.mark.parametrize("strings", [ru, en, uk])
def test_confirmations_use_danger_action_and_gray_cancel(strings):
    for markup in (
        AccountKeyboards.pause_confirm(7, s=strings),
        AccountKeyboards.delete_confirm(7, s=strings),
    ):
        assert len(markup.inline_keyboard) == 1
        assert [button.style for button in markup.inline_keyboard[0]] == ["danger", None]


def test_secrets_are_hidden_by_default():
    assert accounts_handler.is_data_hidden(1001, 2002) is True


@pytest.mark.asyncio
async def test_account_card_does_not_render_secrets_by_default(monkeypatch):
    account = SimpleNamespace(
        id=9,
        username="tester",
        status=AccountStatus.ACTIVE,
        proxy_encrypted="encrypted-proxy",
        golden_key_encrypted="encrypted-key",
        funpay_user_id=123,
        created_at=None,
        last_checked_at=None,
        status_message=None,
    )
    callback = SimpleNamespace(
        data="account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = SimpleNamespace(clear=AsyncMock())
    encryption = SimpleNamespace(
        decrypt=lambda _value: (_ for _ in ()).throw(
            AssertionError("Скрытый прокси и Golden Key не должны расшифровываться")
        )
    )

    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: encryption,
    )

    await accounts_handler._show_account_card(callback, SimpleNamespace(), state)

    rendered = callback.message.edit_text.await_args.args[0]
    assert "203.0.113.10" not in rendered
    assert "SellerFive" not in rendered
    assert "SellerEight" not in rendered
    assert "••••••••" in rendered
    assert "Ключ" not in rendered
    assert rendered.count("━━━━━━━━━━━━━") == 2


@pytest.mark.asyncio
async def test_account_card_shows_full_proxy_only_after_toggle(monkeypatch):
    account = SimpleNamespace(
        id=10,
        username="tester",
        status=AccountStatus.ACTIVE,
        proxy_encrypted="encrypted-proxy",
        golden_key_encrypted="encrypted-key",
        funpay_user_id=None,
        created_at=None,
        last_checked_at=None,
        status_message=None,
    )
    callback = SimpleNamespace(
        data="account:10",
        from_user=SimpleNamespace(id=56),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = SimpleNamespace(clear=AsyncMock())

    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: SimpleNamespace(
            decrypt=lambda value: (
                "203.0.113.10:8000:login:password"
                if value == "encrypted-proxy"
                else (_ for _ in ()).throw(AssertionError("Golden Key прочитан"))
            )
        ),
    )

    await accounts_handler._show_account_card(
        callback,
        SimpleNamespace(),
        state,
        data_hidden=False,
    )

    rendered = callback.message.edit_text.await_args.args[0]
    keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert "203.0.113.10:8000:login:password" in rendered
    assert keyboard.inline_keyboard[2][0].text == ru.acc_hide_proxy_btn
    assert keyboard.inline_keyboard[2][0].callback_data == "toggle_data:10:0:account"


def test_proxy_menu_has_no_visibility_toggle_and_edit_back_returns_to_proxy_menu():
    menu = AccountKeyboards.manage_proxy(42, True, s=ru)
    buttons = [button for row in menu.inline_keyboard for button in row]

    assert all(button.text not in {ru.acc_show_proxy_btn, ru.acc_hide_proxy_btn} for button in buttons)
    assert menu.inline_keyboard[1][0].callback_data == "back_to_account:42"

    edit_back = AccountKeyboards.proxy_edit_cancel(42, s=ru)
    assert edit_back.inline_keyboard[0][0].callback_data == "manage_proxy:42"


@pytest.mark.asyncio
async def test_proxy_management_keeps_proxy_hidden_when_account_card_is_hidden(monkeypatch):
    account = SimpleNamespace(proxy_encrypted="encrypted-proxy")
    callback = SimpleNamespace(
        data="manage_proxy:42",
        from_user=SimpleNamespace(id=56),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = SimpleNamespace(clear=AsyncMock())
    accounts_handler.set_data_hidden(56, 42, True)

    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: (_ for _ in ()).throw(AssertionError("Прокси не должна расшифровываться")),
    )

    await accounts_handler._show_proxy_menu(callback, SimpleNamespace(), state)

    rendered = callback.message.edit_text.await_args.args[0]
    keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    assert "••••••••" in rendered
    assert all(button.text not in {ru.acc_show_proxy_btn, ru.acc_hide_proxy_btn} for button in buttons)


@pytest.mark.asyncio
async def test_proxy_management_shows_proxy_when_account_card_visibility_is_enabled(monkeypatch):
    account = SimpleNamespace(proxy_encrypted="encrypted-proxy")
    callback = SimpleNamespace(
        data="manage_proxy:42",
        from_user=SimpleNamespace(id=56),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = SimpleNamespace(clear=AsyncMock())
    accounts_handler.set_data_hidden(56, 42, False)

    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: SimpleNamespace(
            decrypt=lambda value: "203.0.113.10:8000:login:password"
        ),
    )

    try:
        await accounts_handler._show_proxy_menu(callback, SimpleNamespace(), state)
    finally:
        accounts_handler.set_data_hidden(56, 42, True)

    rendered = callback.message.edit_text.await_args.args[0]
    keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    assert "203.0.113.10:8000:login:password" in rendered
    assert all(button.text not in {ru.acc_show_proxy_btn, ru.acc_hide_proxy_btn} for button in buttons)


@pytest.mark.asyncio
async def test_callback_is_answered_before_account_check(monkeypatch):
    callback = SimpleNamespace(answer=AsyncMock())

    async def assert_answered_first(*_args, **_kwargs):
        callback.answer.assert_awaited_once_with()

    monkeypatch.setattr(accounts_handler, "_check_account", assert_answered_first)

    await accounts_handler.handle_check_account(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_proxy_cannot_be_skipped(monkeypatch):
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=10),
        answer=AsyncMock(),
    )
    monkeypatch.setattr(accounts_handler, "get_strings", lambda _user_id: en)

    await accounts_handler.handle_skip_proxy(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    callback.answer.assert_awaited_once_with(en.acc_proxy_required, show_alert=True)


@pytest.mark.asyncio
async def test_manual_check_uses_account_down_notification(monkeypatch):
    account = SimpleNamespace(username="tester")
    callback = SimpleNamespace(
        data="check_account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "check_account",
        AsyncMock(return_value={
            "success": False,
            "error": "Аккаунт недоступен.",
            "account": account,
        }),
    )

    await accounts_handler._check_account(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    rendered = callback.message.edit_text.await_args_list[-1].args[0]
    assert "Аккаунт отключился" in rendered
    assert "Аккаунт недоступен." in rendered
    assert "Ошибка проверки" not in rendered


@pytest.mark.asyncio
async def test_manual_check_uses_redesigned_success_screen(monkeypatch):
    account = SimpleNamespace(
        username="tester",
        funpay_user_id=123,
    )
    callback = SimpleNamespace(
        data="check_account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "check_account",
        AsyncMock(return_value={
            "success": True,
            "account": account,
            "username": "tester",
            "ping_ms": 37,
            "ip": "203.0.113.10",
        }),
    )

    await accounts_handler._check_account(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    rendered = callback.message.edit_text.await_args_list[-1].args[0]
    keyboard = callback.message.edit_text.await_args_list[-1].kwargs["reply_markup"]
    assert "🟢 <b>Аккаунт работает</b>" in rendered
    assert "👤 <b>FunPay-профиль</b>" in rendered
    assert "Golden Key: <code>активен</code>" in rendered
    assert "🌐 <b>Подключение</b>" in rendered
    assert "Отклик: <code>37 мс</code>" in rendered
    assert keyboard.inline_keyboard[0][0].callback_data == "check_account:9"


def test_account_error_copy_matches_approved_wording():
    assert "Возможно, аккаунт больше недоступен." in (
        accounts_handler._account_not_found_text()
    )
    assert "Для работы аккаунта нужен прокси." in (
        accounts_handler._proxy_required_text()
    )
    assert "Данный аккаунт уже добавлен в модуль." in (
        accounts_handler._account_connection_conflict_text(
            "Аккаунт уже подключён"
        )
    )
    assert "Данный аккаунт привязан к другому пользователю Telegram." in (
        accounts_handler._account_connection_conflict_text(
            "Аккаунт привязан к другому пользователю Telegram"
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", [True, False])
async def test_proxy_check_respects_account_proxy_visibility(monkeypatch, hidden):
    account = SimpleNamespace(
        proxy_encrypted="encrypted-proxy",
        golden_key_encrypted="encrypted-key",
    )
    callback = SimpleNamespace(
        data="check_proxy:42",
        from_user=SimpleNamespace(id=56),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    accounts_handler.set_data_hidden(56, 42, hidden)
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        "services.encryption_service.get_encryption_service",
        lambda: SimpleNamespace(
            decrypt=lambda value: {
                "encrypted-proxy": "203.0.113.10:8000:login:password",
                "encrypted-key": "golden-key",
            }[value]
        ),
    )
    monkeypatch.setattr(
        "funpay_api.account.try_connect_with_proxy",
        lambda *_args, **_kwargs: {
            "success": True,
            "protocol": "http",
            "working_proxy": "203.0.113.10:8000:login:password",
            "ping_ms": 41,
        },
    )

    try:
        await accounts_handler._check_proxy_only(
            callback,
            SimpleNamespace(),
            SimpleNamespace(),
        )
    finally:
        accounts_handler.set_data_hidden(56, 42, True)

    rendered = callback.message.edit_text.await_args_list[-1].args[0]
    assert "🟢 <b>Прокси работает</b>" in rendered
    assert "🌐 <b>Данные подключения</b>" in rendered
    if hidden:
        assert "203.0.113.10:8000:login:password" not in rendered
        assert "••••••••" in rendered
    else:
        assert "203.0.113.10:8000:login:password" in rendered


@pytest.mark.asyncio
async def test_pause_and_resume_set_explicit_state(monkeypatch):
    callback = SimpleNamespace(
        data="confirm_pause:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
        model_copy=lambda update: SimpleNamespace(
            data=update["data"],
            from_user=SimpleNamespace(id=55),
            message=SimpleNamespace(edit_text=AsyncMock()),
        ),
    )
    paused_account = SimpleNamespace(
        id=9,
        username="tester",
        status=AccountStatus.PAUSED,
        proxy_encrypted="proxy",
    )
    set_paused = AsyncMock(return_value=paused_account)
    show_account = AsyncMock()
    monkeypatch.setattr(accounts_handler.AccountService, "set_paused", set_paused)
    monkeypatch.setattr(accounts_handler, "_show_account_card", show_account)

    await accounts_handler._set_pause_state(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
        paused=True,
    )
    await accounts_handler._set_pause_state(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
        paused=True,
    )

    assert set_paused.await_count == 2
    assert all(call.kwargs["paused"] is True for call in set_paused.await_args_list)
    assert show_account.await_count == 2
    assert all(
        call.args[0].data == "account:9"
        for call in show_account.await_args_list
    )


@pytest.mark.asyncio
async def test_paused_account_card_never_shows_reason(monkeypatch):
    account = SimpleNamespace(
        id=9,
        username="tester",
        status=AccountStatus.PAUSED,
        proxy_encrypted=None,
        funpay_user_id=123,
        created_at=None,
        last_checked_at=None,
        status_message="Приостановлен пользователем",
    )
    callback = SimpleNamespace(
        data="account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._show_account_card(
        callback,
        SimpleNamespace(),
        SimpleNamespace(clear=AsyncMock()),
    )

    rendered = callback.message.edit_text.await_args.args[0]
    assert "Приостановлен" in rendered
    assert "Причина" not in rendered


@pytest.mark.asyncio
async def test_pause_confirmation_uses_requested_text(monkeypatch):
    account = SimpleNamespace(id=9, username="SellerSeven")
    callback = SimpleNamespace(
        data="pause_account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._show_pause_confirm(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    rendered = callback.message.edit_text.await_args.args[0]
    assert "⏸ <b>Приостановить аккаунт</b>" in rendered
    assert "Все действия бота для данного аккаунта будут остановлены." in rendered
    assert "SellerSeven" not in rendered
    assert "Возобновить работу можно в любой момент." in rendered


@pytest.mark.asyncio
async def test_delete_confirmation_uses_requested_text(monkeypatch):
    account = SimpleNamespace(
        id=9,
        username="SellerSeven",
        funpay_user_id=123,
    )
    callback = SimpleNamespace(
        data="delete_account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._show_delete_confirm(
        callback,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    rendered = callback.message.edit_text.await_args.args[0]
    assert "⚠️ <b>Удаление аккаунта</b>" in rendered
    assert "SellerSeven" not in rendered
    assert "Вы действительно хотите удалить этот аккаунт?" in rendered
    assert "Это действие необратимо." in rendered


@pytest.mark.asyncio
async def test_change_key_prompt_uses_generic_golden_key_copy(monkeypatch):
    account = SimpleNamespace(id=9, username="SellerSeven", proxy_encrypted="proxy")
    callback = SimpleNamespace(
        data="change_key:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(message_id=77, edit_text=AsyncMock()),
    )
    state = SimpleNamespace(set_state=AsyncMock(), update_data=AsyncMock())
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._start_change_key(callback, SimpleNamespace(), state)

    rendered = callback.message.edit_text.await_args.args[0]
    assert "🔑 <b>Golden Key</b>" in rendered
    assert "Отправьте новый Golden Key." in rendered
    assert "Изменение Golden Key" not in rendered
    assert "SellerSeven" not in rendered


@pytest.mark.asyncio
async def test_successful_account_delete_returns_to_accounts_list(monkeypatch):
    callback = SimpleNamespace(
        data="delete_account_confirm:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    bot = SimpleNamespace()
    state = SimpleNamespace()
    show_accounts = AsyncMock()
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "delete_account",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(accounts_handler, "_back_to_accounts_list", show_accounts)

    await accounts_handler._delete_account(callback, bot, state)

    show_accounts.assert_awaited_once_with(callback, bot, state)
    callback.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proxy_encrypted", "title"),
    [(None, "Добавление прокси"), ("encrypted", "Обновление прокси")],
)
async def test_proxy_input_prompt_uses_redesigned_copy(
    monkeypatch,
    proxy_encrypted,
    title,
):
    account = SimpleNamespace(id=9, proxy_encrypted=proxy_encrypted)
    callback = SimpleNamespace(
        data="edit_proxy:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(message_id=77, edit_text=AsyncMock()),
    )
    state = SimpleNamespace(set_state=AsyncMock(), update_data=AsyncMock())
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._start_edit_proxy(callback, SimpleNamespace(), state)

    rendered = callback.message.edit_text.await_args.args[0]
    assert f"🌐 <b>{title}</b>" in rendered
    assert "Поддерживаются <code>HTTP</code> и <code>SOCKS5</code>." in rendered
    assert "ip:port:login:password" in rendered
    assert "Отправьте новый прокси." in rendered


@pytest.mark.asyncio
async def test_account_card_humanizes_stored_technical_reason(monkeypatch):
    account = SimpleNamespace(
        id=9,
        username="tester",
        status=AccountStatus.ERROR,
        proxy_encrypted="encrypted-proxy",
        golden_key_encrypted="secret-reference",
        funpay_user_id=123,
        created_at=None,
        last_checked_at=None,
        status_message="SOCKSHTTPSConnectionPool(host='funpay.com'): Read timed out",
    )
    callback = SimpleNamespace(
        data="account:9",
        from_user=SimpleNamespace(id=55),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )

    await accounts_handler._show_account_card(
        callback,
        SimpleNamespace(),
        SimpleNamespace(clear=AsyncMock()),
    )

    rendered = callback.message.edit_text.await_args.args[0]
    assert "FunPay не ответил вовремя через подключённый прокси" in rendered
    assert "ConnectionPool" not in rendered
    assert "Read timed out" not in rendered
