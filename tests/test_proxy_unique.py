from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from database.models import Base, FunPayAccount, User
from services import account_service
from services.account_service import AccountService, ProxyInUseError, proxy_identity

PROXY = "10.0.0.1:8000:alice:secret"


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    path = (tmp_path / "p.sqlite").as_posix()
    sync_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(sync_engine, tables=[
        Base.metadata.tables[name] for name in (
            "users", "funpay_accounts", "account_settings",
        )
    ])
    with sessionmaker(sync_engine).begin() as seed:
        seed.add_all([User(id=1, username="owner"), User(id=2, username="stranger")])
        seed.flush()
        seed.add(FunPayAccount(
            id=10, user_id=1, username="SellerOne", golden_key_encrypted="ref",
            proxy_encrypted=f"enc:{PROXY}",
        ))
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def get_session():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr(account_service, "get_session", get_session)
    monkeypatch.setattr(
        account_service, "get_encryption_service",
        lambda: SimpleNamespace(
            encrypt=lambda v: f"enc:{v}",
            decrypt=lambda v: v.removeprefix("enc:"),
            store_secret=lambda v: "ref",
            delete_secret=lambda v: None,
        ),
    )
    yield get_session
    await engine.dispose()


def test_identity_ignores_protocol_and_input_format():
    assert proxy_identity(PROXY) == proxy_identity("socks5://alice:secret@10.0.0.1:8000")
    assert proxy_identity(PROXY) == proxy_identity("http://alice:other-pass@10.0.0.1:8000")
    assert proxy_identity(PROXY) != proxy_identity("10.0.0.1:8001:alice:secret")
    assert proxy_identity(PROXY) != proxy_identity("10.0.0.1:8000:bob:secret")
    assert proxy_identity("garbage") is None


@pytest.mark.asyncio
async def test_second_own_account_on_same_proxy_is_rejected_with_its_name(db):
    with pytest.raises(ProxyInUseError) as error:
        await AccountService.add_account(1, "key", "SellerFour", 2, PROXY)
    assert error.value.username == "SellerOne"

    async with db() as session:
        assert await session.get(FunPayAccount, 11) is None


@pytest.mark.asyncio
async def test_foreign_account_name_is_never_revealed(db):
    with pytest.raises(ProxyInUseError) as error:
        await AccountService.add_account(2, "key", "Other", 3, "socks5://alice:x@10.0.0.1:8000")
    assert error.value.username is None


@pytest.mark.asyncio
async def test_account_with_own_proxy_connects(db):
    account = await AccountService.add_account(1, "key", "SellerFour", 2, "10.0.0.2:8000:alice:secret")
    assert account.username == "SellerFour"


@pytest.mark.asyncio
async def test_replacing_proxy_with_a_taken_one_is_rejected(db):
    second = await AccountService.add_account(1, "key", "SellerFour", 2, "10.0.0.2:8000:alice:secret")
    with pytest.raises(ProxyInUseError):
        await AccountService.update_proxy(second.id, 1, PROXY)
    assert await AccountService.update_proxy(10, 1, "socks5://alice:secret@10.0.0.1:8000")


@pytest.mark.asyncio
async def test_protocol_switch_keeps_legacy_shared_proxy_working(db):
    async with db() as session:
        session.add(FunPayAccount(
            id=12, user_id=1, username="SellerThree", golden_key_encrypted="ref",
            proxy_encrypted=f"enc:{PROXY}",
        ))
    updated = await AccountService.update_proxy(12, 1, "socks5://alice:secret@10.0.0.1:8000")
    assert updated is not None


@pytest.mark.asyncio
async def test_handler_refuses_before_golden_key_goes_through_the_proxy(monkeypatch):
    from telegram.handlers import accounts as handler

    validate = Mock()
    monkeypatch.setattr(AccountService, "validate_golden_key", validate)
    monkeypatch.setattr(
        AccountService, "ensure_proxy_is_free",
        AsyncMock(side_effect=ProxyInUseError("SellerOne")),
    )
    bot = SimpleNamespace(
        delete_message=AsyncMock(), edit_message_text=AsyncMock(), send_message=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"golden_key": "key", "prompt_msg_id": 5}),
        update_data=AsyncMock(), set_state=AsyncMock(), clear=AsyncMock(),
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=1), message_id=9, text=PROXY,
    )
    monkeypatch.setattr(handler, "StateData", SimpleNamespace(GOLDEN_KEY="golden_key"))

    await handler._process_proxy(message, bot, state)

    validate.assert_not_called()
    text = bot.edit_message_text.await_args_list[-1].args[0]
    assert "Прокси уже занят" in text and "SellerOne" in text
    state.clear.assert_not_called()


@pytest.mark.parametrize("lang", ["en", "uk"])
def test_refusal_is_fully_translated(lang):
    import re

    from telegram.handlers.accounts import _proxy_in_use_text
    from telegram.locales.translator import translate

    text = translate(_proxy_in_use_text(ProxyInUseError("SellerOne")), lang)
    leftover = re.sub(r"[^А-Яа-яЁё ]", "", text.replace("SellerOne", "")).split()
    assert not [w for w in leftover if re.search("[ЫыЭэЪъЁё]", w) or lang == "en"]
