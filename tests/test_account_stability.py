import asyncio
from contextlib import contextmanager
import inspect
from unittest.mock import AsyncMock

import pytest

from database.models import AccountStatus, FunPayAccount, User, WorkerState
from funpay_api.exceptions import AuthenticationError, ProxyError, RequestError


def _session_context(factory):
    @contextmanager
    def context():
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return context


def test_telegram_starts_before_slow_funpay_account_checks():
    from bot import main

    source = inspect.getsource(main.main)

    assert source.index("dp.start_polling") < source.index("worker_manager.start_all")


def test_startup_retries_temporary_proxy_failure(monkeypatch):
    from workers import manager

    class FakeAccount:
        attempts = 0

        def __init__(self, golden_key, proxy):
            self.golden_key = golden_key
            self.proxy = proxy
            self.username = "seller"

        def get(self):
            type(self).attempts += 1
            if self.attempts < 3:
                raise ProxyError("temporary connection reset")

    sleeps = []
    monkeypatch.setattr(manager, "Account", FakeAccount)
    monkeypatch.setattr(manager.time, "sleep", sleeps.append)

    account = manager._initialize_funpay_account("key", {"https": "proxy"})

    assert account.username == "seller"
    assert FakeAccount.attempts == 3
    assert sleeps == [2, 4]


def test_startup_confirms_404_three_times(monkeypatch):
    from workers import manager

    class MissingAccount:
        attempts = 0

        def __init__(self, golden_key, proxy):
            pass

        def get(self):
            type(self).attempts += 1
            raise RequestError("Ошибка 404")

    monkeypatch.setattr(manager, "Account", MissingAccount)
    monkeypatch.setattr(manager.time, "sleep", lambda _: None)

    with pytest.raises(RequestError):
        manager._initialize_funpay_account("key", {"https": "proxy"})

    assert MissingAccount.attempts == 3


def test_startup_does_not_retry_authentication_error(monkeypatch):
    from workers import manager

    class InvalidAccount:
        attempts = 0

        def __init__(self, golden_key, proxy):
            pass

        def get(self):
            type(self).attempts += 1
            raise AuthenticationError("Невалидный golden_key")

    monkeypatch.setattr(manager, "Account", InvalidAccount)
    monkeypatch.setattr(manager.time, "sleep", lambda _: None)

    with pytest.raises(AuthenticationError):
        manager._initialize_funpay_account("key", {"https": "proxy"})

    assert InvalidAccount.attempts == 1


def test_restart_immediately_rechecks_error_account(sync_session, monkeypatch):
    from workers import manager

    session = sync_session()
    session.add(User(id=77, username="owner"))
    session.add_all([
        FunPayAccount(
            id=1,
            user_id=77,
            username="active",
            golden_key_encrypted="key-1",
            proxy_encrypted="proxy-1",
            status=AccountStatus.ACTIVE,
        ),
        FunPayAccount(
            id=2,
            user_id=77,
            username="retry-now",
            golden_key_encrypted="key-2",
            proxy_encrypted="proxy-2",
            status=AccountStatus.ERROR,
            status_message="temporary proxy error",
        ),
    ])
    session.commit()
    session.close()

    class Encryption:
        @staticmethod
        def decrypt(value):
            return value

    monkeypatch.setattr(manager, "get_session_sync", _session_context(sync_session))
    monkeypatch.setattr(manager, "get_encryption_service", lambda: Encryption())
    monkeypatch.setattr(manager, "parse_proxy", lambda value: {"https": value})
    monkeypatch.setattr(manager.config, "TOTAL_SHARDS", 1)
    monkeypatch.setattr(manager.config, "SHARD_ID", 0)

    accounts = manager.WorkerManager()._get_active_accounts()

    assert set(accounts) == {1, 2}


def test_successful_connection_clears_stale_error(sync_session, monkeypatch):
    from workers import account_health

    session = sync_session()
    session.add(User(id=88, username="owner"))
    session.add(
        FunPayAccount(
            id=3,
            user_id=88,
            username="seller",
            golden_key_encrypted="key",
            status=AccountStatus.ERROR,
            status_message="proxy failed",
        )
    )
    session.add(
        WorkerState(
            account_id=3,
            proxy_was_down=True,
        )
    )
    session.commit()
    session.close()

    monkeypatch.setattr(
        account_health,
        "get_session_sync",
        _session_context(sync_session),
    )
    account_health.mark_account_available(3)

    session = sync_session()
    account = session.query(FunPayAccount).filter_by(id=3).one()
    state = session.query(WorkerState).filter_by(account_id=3).one()
    assert account.status == AccountStatus.ACTIVE
    assert account.status_message is None
    assert state.proxy_was_down is False
    session.close()


@pytest.mark.asyncio
async def test_session_refresh_retries_without_separate_proxy_probe(monkeypatch):
    from workers import session_refresher

    class FakeAsyncAccount:
        attempts = 0
        refresh_flags = []

        async def get(self, update_phpsessid=False):
            self.attempts += 1
            self.refresh_flags.append(update_phpsessid)
            if self.attempts < 3:
                raise ProxyError("temporary timeout")

    account = FakeAsyncAccount()
    sleep = AsyncMock()
    monkeypatch.setattr(session_refresher.asyncio, "sleep", sleep)

    await session_refresher._refresh_account_session(account)

    assert account.attempts == 3
    assert account.refresh_flags == [True, True, True]
    assert sleep.await_count == 2
    assert not hasattr(session_refresher, "_check_proxy_status")


@pytest.mark.asyncio
async def test_manual_check_retries_three_times_then_marks_account_unavailable(
    async_session, monkeypatch
):
    from services import account_service

    async with async_session() as session:
        session.add(User(id=99, username="owner"))
        session.add(FunPayAccount(
            id=4,
            user_id=99,
            username="seller",
            golden_key_encrypted="key",
            proxy_encrypted="proxy",
            status=AccountStatus.ACTIVE,
        ))
        await session.commit()

    encryption = type("Encryption", (), {"decrypt": staticmethod(lambda value: value)})()
    monkeypatch.setattr(account_service, "get_session", async_session)
    monkeypatch.setattr(account_service, "get_encryption_service", lambda: encryption)
    captured = {}

    def validate(*_args, **kwargs):
        captured.update(kwargs)
        return {
            "success": False,
            "error": "Таймаут подключения через HTTP",
            "transient": True,
        }

    monkeypatch.setattr(account_service.AccountService, "validate_golden_key", validate)

    result = await account_service.AccountService.check_account(4, 99)

    assert captured["attempts"] == 3
    assert captured["timeout"] == 20
    assert result["error"] == "Аккаунт недоступен."
    async with async_session() as session:
        account = await session.get(FunPayAccount, 4)
        assert account.status == AccountStatus.ERROR
        assert account.status_message == "Аккаунт недоступен."


@pytest.mark.asyncio
async def test_manual_check_saves_working_proxy_protocol(async_session, monkeypatch):
    from services import account_service

    async with async_session() as session:
        session.add(User(id=101, username="owner"))
        session.add(FunPayAccount(
            id=6,
            user_id=101,
            username="seller",
            golden_key_encrypted="key",
            proxy_encrypted="http://user:pass@host:8000",
            status=AccountStatus.ERROR,
        ))
        await session.commit()

    encryption = type(
        "Encryption",
        (),
        {
            "decrypt": staticmethod(lambda value: value),
            "encrypt": staticmethod(lambda value: f"encrypted:{value}"),
        },
    )()
    monkeypatch.setattr(account_service, "get_session", async_session)
    monkeypatch.setattr(account_service, "get_encryption_service", lambda: encryption)
    monkeypatch.setattr(
        account_service.AccountService,
        "validate_golden_key",
        lambda *_args, **_kwargs: {
            "success": True,
            "username": "seller",
            "working_proxy": "socks5h://user:pass@host:8000",
        },
    )

    result = await account_service.AccountService.check_account(6, 101)

    assert result["success"] is True
    async with async_session() as session:
        account = await session.get(FunPayAccount, 6)
        assert account.status == AccountStatus.ACTIVE
        assert account.proxy_encrypted == "encrypted:socks5h://user:pass@host:8000"


@pytest.mark.asyncio
async def test_repeated_manual_checks_share_one_request(monkeypatch):
    from services import account_service

    calls = 0
    release = asyncio.Event()

    async def fake_check(account_id, telegram_id, *, activate_on_success=True):
        nonlocal calls
        calls += 1
        await release.wait()
        return {"success": True, "ids": (account_id, telegram_id)}

    monkeypatch.setattr(
        account_service.AccountService,
        "_check_account_once",
        fake_check,
    )

    first = asyncio.create_task(account_service.AccountService.check_account(7, 102))
    await asyncio.sleep(0)
    second = asyncio.create_task(account_service.AccountService.check_account(7, 102))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second)

    assert calls == 1
    assert results == [
        {"success": True, "ids": (7, 102)},
        {"success": True, "ids": (7, 102)},
    ]


@pytest.mark.asyncio
async def test_manual_pause_clears_status_reason(async_session, monkeypatch):
    from services import account_service

    async with async_session() as session:
        session.add(User(id=100, username="owner"))
        session.add(FunPayAccount(
            id=5,
            user_id=100,
            username="seller",
            golden_key_encrypted="key",
            proxy_encrypted="proxy",
            status=AccountStatus.ERROR,
            status_message="Аккаунт недоступен.",
        ))
        await session.commit()

    monkeypatch.setattr(account_service, "get_session", async_session)

    await account_service.AccountService.set_paused(5, 100, paused=True)

    async with async_session() as session:
        account = await session.get(FunPayAccount, 5)
        assert account.status == AccountStatus.PAUSED
        assert account.status_message is None
