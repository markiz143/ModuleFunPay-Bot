import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from database.models import AccountStatus, Base, FunPayAccount, User, WorkerState
from funpay_api.exceptions import AuthenticationError
from services.account_service import AccountService
from workers import account_health, session_refresher


@pytest_asyncio.fixture
async def recovery_db(tmp_path, monkeypatch):
    path = (tmp_path / "recovery.sqlite").as_posix()
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    sync_factory = sessionmaker(engine)
    async_engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(async_engine, expire_on_commit=False)

    @contextmanager
    def sync_session():
        with sync_factory.begin() as session:
            yield session

    monkeypatch.setattr(account_health, "get_session_sync", sync_session)
    monkeypatch.setattr(session_refresher, "get_session", factory)
    monkeypatch.setattr("services.account_service.get_session", factory)
    monkeypatch.setattr(
        "services.account_service.get_encryption_service",
        lambda: SimpleNamespace(decrypt=lambda value: value, encrypt=lambda value: value),
    )
    monkeypatch.setattr(
        AccountService, "validate_golden_key",
        Mock(return_value={"success": True, "username": "seller"}),
    )
    with sync_session() as session:
        session.add(User(id=123, username="seller"))
        session.flush()
        session.add(FunPayAccount(
            id=1, user_id=123, username="seller",
            golden_key_encrypted="test-key", proxy_encrypted="test-proxy",
            status=AccountStatus.ACTIVE,
        ))
        session.add(WorkerState(account_id=1, is_running=False))
    yield factory
    await async_engine.dispose()
    engine.dispose()


def report_down():
    return account_health.mark_account_unavailable(
        account_id=1, user_id=123, account_name="seller", bot=Mock(),
        error=AuthenticationError("Невалидный golden_key"),
    )


@pytest.mark.asyncio
async def test_failed_recovery_cycles_notify_only_after_real_reconnection(
    recovery_db, monkeypatch,
):
    down = Mock()
    restored = AsyncMock()
    monkeypatch.setattr("workers.notification_sender.send_notification", down)
    monkeypatch.setattr(session_refresher, "_send_restored_notification", restored)
    reason = report_down()
    assert down.call_count == 1

    async def failed_start(*args):
        async with recovery_db() as session:
            assert (await session.get(FunPayAccount, 1)).status == AccountStatus.ERROR
        report_down()
        return False

    ensure = AsyncMock(side_effect=failed_start)
    monkeypatch.setattr(session_refresher, "_ensure_account_workers", ensure)
    manager = SimpleNamespace(bot=Mock())
    for _ in range(3):
        await session_refresher._check_error_accounts(manager, threading.Event())
    assert ensure.await_count == 3
    assert down.call_count == 1
    restored.assert_not_awaited()
    async with recovery_db() as session:
        account = await session.get(FunPayAccount, 1)
        assert account.status == AccountStatus.ERROR
        assert account.status_message == reason

    async def successful_start(*args):
        account_health.mark_account_available(1)
        return True

    ensure.side_effect = successful_start
    await session_refresher._check_error_accounts(manager, threading.Event())
    await session_refresher._check_error_accounts(manager, threading.Event())
    restored.assert_awaited_once()
    assert ensure.await_count == 4
    assert down.call_count == 1

    report_down()
    report_down()
    assert down.call_count == 2


@pytest.mark.asyncio
async def test_background_check_keeps_error_and_manual_check_still_activates(
    recovery_db, monkeypatch,
):
    monkeypatch.setattr("workers.notification_sender.send_notification", Mock())
    reason = report_down()
    result = await AccountService.check_account(1, 123, activate_on_success=False)
    assert result["success"] is True
    async with recovery_db() as session:
        account = await session.get(FunPayAccount, 1)
        assert account.status == AccountStatus.ERROR
        assert account.status_message == reason
    result = await AccountService.check_account(1, 123)
    assert result["success"] is True
    async with recovery_db() as session:
        assert (await session.get(FunPayAccount, 1)).status == AccountStatus.ACTIVE


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
async def test_hourly_refresh_waits_for_workers_before_announcing_recovery(
    recovery_db, monkeypatch, started,
):
    down = Mock()
    restored = AsyncMock()
    monkeypatch.setattr("workers.notification_sender.send_notification", down)
    monkeypatch.setattr(session_refresher, "_send_restored_notification", restored)
    report_down()
    monkeypatch.setattr(session_refresher, "sleep_or_stop", AsyncMock(side_effect=[False, False, True]))
    monkeypatch.setattr(session_refresher, "time", SimpleNamespace(time=Mock(side_effect=[3601, 7202])))
    monkeypatch.setattr(session_refresher, "_check_error_accounts", AsyncMock())
    monkeypatch.setattr(session_refresher, "_refresh_account_session", AsyncMock())
    monkeypatch.setattr(session_refresher, "_check_balance_notification", Mock())
    monkeypatch.setattr(session_refresher, "AsyncAccount", lambda account: account)

    async def ensure_workers(*args):
        async with recovery_db() as session:
            assert (await session.get(FunPayAccount, 1)).status == AccountStatus.ERROR
        if not started:
            report_down()
        return started

    monkeypatch.setattr(session_refresher, "_ensure_account_workers", ensure_workers)
    manager = SimpleNamespace(bot=Mock(), _account_workers={
        1: {"user_id": 123, "fp_account": SimpleNamespace(username="seller", total_balance=0)},
    })
    await session_refresher.session_refresh_loop(manager, threading.Event())
    assert down.call_count == 1
    assert restored.await_count == int(started)
    async with recovery_db() as session:
        expected = AccountStatus.ACTIVE if started else AccountStatus.ERROR
        assert (await session.get(FunPayAccount, 1)).status == expected
