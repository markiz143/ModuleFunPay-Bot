import asyncio
import json
from contextlib import contextmanager
from unittest.mock import MagicMock

from database.models import AccountSettings
from services import async_runtime, vacation_control


def _session_context(sync_session):
    @contextmanager
    def factory():
        session = sync_session()
        try:
            yield session
        finally:
            session.close()

    return factory


def _lock(acquired=True):
    @contextmanager
    def factory(*args, **kwargs):
        yield acquired

    return factory


def test_vacation_control_hides_active_lots(sync_session, monkeypatch):
    with sync_session() as session:
        session.add(
            AccountSettings(
                account_id=1,
                vacation_enabled=True,
                vacation_pause_automations=True,
                vacation_deactivate_lots=True,
            )
        )
        session.commit()

    monkeypatch.setattr(
        vacation_control,
        "get_session_sync",
        _session_context(sync_session),
    )
    monkeypatch.setattr(vacation_control, "redis_lock", _lock())
    fp = MagicMock()
    fp.get_lots.return_value = [
        {"lot_id": 101, "active": True},
        {"lot_id": 102, "active": False},
    ]

    assert vacation_control.vacation_automations_paused(1) is True
    assert vacation_control.enforce_vacation_lot_state(1, fp) == 1
    fp.set_lot_active.assert_called_once_with(101, False)


def test_vacation_restore_runs_in_persisted_batches(sync_session, monkeypatch):
    lot_ids = list(range(101, 113))
    with sync_session() as session:
        session.add(
            AccountSettings(
                account_id=2,
                vacation_enabled=False,
                vacation_deactivate_lots=True,
                vacation_saved_lots=json.dumps(lot_ids),
            )
        )
        session.commit()

    monkeypatch.setattr(
        vacation_control,
        "get_session_sync",
        _session_context(sync_session),
    )
    monkeypatch.setattr(vacation_control, "redis_lock", _lock())
    fp = MagicMock()

    assert vacation_control.enforce_vacation_lot_state(2, fp) == 10
    assert [call.args for call in fp.set_lot_active.call_args_list] == [
        (lot_id, True) for lot_id in lot_ids[:10]
    ]
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=2).one()
        assert json.loads(settings.vacation_saved_lots) == lot_ids[10:]

    fp.reset_mock()
    assert vacation_control.enforce_vacation_lot_state(2, fp) == 2
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=2).one()
        assert settings.vacation_saved_lots is None


def test_vacation_restore_keeps_queue_after_rate_limit(sync_session, monkeypatch):
    with sync_session() as session:
        session.add(
            AccountSettings(
                account_id=3,
                vacation_enabled=False,
                vacation_deactivate_lots=True,
                vacation_saved_lots=json.dumps([201, 202, 203]),
            )
        )
        session.commit()

    monkeypatch.setattr(
        vacation_control,
        "get_session_sync",
        _session_context(sync_session),
    )
    monkeypatch.setattr(vacation_control, "redis_lock", _lock())
    fp = MagicMock()
    fp.set_lot_active.side_effect = [None, RuntimeError("HTTP 429"), None]

    assert vacation_control.enforce_vacation_lot_state(3, fp) == 1
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=3).one()
        assert json.loads(settings.vacation_saved_lots) == [203, 202]


def test_background_work_is_not_started_during_shutdown_vacation(monkeypatch):
    called = False

    def operation():
        nonlocal called
        called = True

    async def stop_wait(*args, **kwargs):
        return False

    monkeypatch.setattr(vacation_control, "wait_for_vacation_resume", stop_wait)

    result = asyncio.run(async_runtime.run_background(1, operation))

    assert result is None
    assert called is False


def test_foreground_business_work_passes_through_vacation_guard(monkeypatch):
    waited = []

    async def wait(account_id, **kwargs):
        waited.append(account_id)
        return True

    monkeypatch.setattr(vacation_control, "wait_for_vacation_resume", wait)

    result = asyncio.run(
        async_runtime.run_foreground(
            7,
            lambda: "done",
            operation="plugin-delivery",
        )
    )

    assert result == "done"
    assert waited == [7]


def test_funpay_poll_remains_live_during_vacation(monkeypatch):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("polling must not wait for vacation")

    monkeypatch.setattr(
        vacation_control,
        "wait_for_vacation_resume",
        fail_if_called,
    )

    result = asyncio.run(
        async_runtime.run_foreground(
            7,
            lambda: "polled",
            operation="funpay-poll",
        )
    )

    assert result == "polled"
