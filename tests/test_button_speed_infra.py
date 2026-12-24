# pyright: reportAttributeAccessIssue=false, reportArgumentType=false

import asyncio
import time
from types import SimpleNamespace

import pytest

import database.session as db_session
from telegram.middlewares.ui_db_scope import UiDbScopeMiddleware


class _FakeSyncSession:
    def __init__(self, tag):
        self.tag = tag
        self.closed = False

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True


class _FakeAsyncSession:
    def __init__(self, tag):
        self.tag = tag

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        pass

    async def rollback(self):
        pass


@pytest.fixture
def fake_factories(monkeypatch):
    monkeypatch.setattr(db_session, "_sync_session_factory", lambda: _FakeSyncSession("shared"))
    monkeypatch.setattr(db_session, "_ui_sync_session_factory", lambda: _FakeSyncSession("ui"))
    monkeypatch.setattr(db_session, "async_session_factory", lambda: _FakeAsyncSession("shared"))
    monkeypatch.setattr(db_session, "_ui_async_session_factory", lambda: _FakeAsyncSession("ui"))


def test_sync_session_uses_ui_pool_only_inside_scope(fake_factories):
    with db_session.get_session_sync() as s:
        assert s.tag == "shared"
    with db_session.ui_db_scope():
        with db_session.get_session_sync() as s:
            assert s.tag == "ui"
    with db_session.get_session_sync() as s:
        assert s.tag == "shared"


def test_ui_scope_falls_back_when_ui_pool_disabled(monkeypatch, fake_factories):
    monkeypatch.setattr(db_session, "_ui_sync_session_factory", None)
    monkeypatch.setattr(db_session, "_ui_async_session_factory", None)
    with db_session.ui_db_scope():
        with db_session.get_session_sync() as s:
            assert s.tag == "shared"


@pytest.mark.asyncio
async def test_async_session_uses_ui_pool_inside_scope(fake_factories):
    async with db_session.get_session() as s:
        assert s.tag == "shared"
    with db_session.ui_db_scope():
        async with db_session.get_session() as s:
            assert s.tag == "ui"


@pytest.mark.asyncio
async def test_middleware_sets_scope_and_resets_after_error(fake_factories):
    seen = []

    async def handler(event, data):
        seen.append(db_session.in_ui_db_scope())
        seen.append(await asyncio.to_thread(db_session.in_ui_db_scope))
        raise RuntimeError("handler failed")

    with pytest.raises(RuntimeError):
        await UiDbScopeMiddleware()(handler, SimpleNamespace(), {})
    assert seen == [True, True]
    assert db_session.in_ui_db_scope() is False


def test_loop_lag_monitor_reports_blocking_call():
    from services.loop_lag_monitor import LoopLagMonitor

    loop = asyncio.new_event_loop()
    reports = []
    try:
        import threading

        monitor = LoopLagMonitor(loop, threading.get_ident(), threshold_s=0.15)
        monitor._report = lambda ms, sample: reports.append((ms, sample))

        def blocking_handler():
            time.sleep(0.45)

        async def scenario():
            await asyncio.sleep(0.2)
            blocking_handler()
            await asyncio.sleep(0.3)

        monitor.start()
        loop.run_until_complete(scenario())
        monitor.stop()
    finally:
        loop.close()

    assert reports, "stall was not detected"
    duration, sample = reports[0]
    assert duration >= 250
    assert any("blocking_handler" in frame for frame in sample)


@pytest.mark.asyncio
async def test_ui_executor_routes_only_update_work(monkeypatch):
    import threading

    from services import ui_executor

    monkeypatch.setenv("UI_EXECUTOR_MAX_WORKERS", "2")
    ui_executor.install()
    try:
        outside = await asyncio.to_thread(lambda: threading.current_thread().name)
        with db_session.ui_db_scope():
            inside = await asyncio.to_thread(lambda: threading.current_thread().name)
            scoped = await asyncio.to_thread(db_session.in_ui_db_scope)
        assert inside.startswith("ui-exec")
        assert not outside.startswith("ui-exec")
        assert scoped is True
    finally:
        ui_executor.uninstall()
    assert asyncio.to_thread is ui_executor._original_to_thread


def test_safe_test_mode_never_starts_workers(monkeypatch):
    import workers.manager as manager

    monkeypatch.setattr(manager, "config", SimpleNamespace(SAFE_TEST_MODE=True))
    wm = object.__new__(manager.WorkerManager)
    assert wm._start_account_workers(1, {}) is False
