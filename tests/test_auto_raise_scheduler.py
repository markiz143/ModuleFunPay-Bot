from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock


from database.models import (
    AccountSettings,
    AutoRaiseCategoryState,
    FunPayAccount,
    RaiseLog,
    User,
    WorkerState,
)
from workers import auto_raise


def _categories() -> list[dict]:
    return [
        {
            "game_id": 10,
            "subcategory_ids": [101],
            "title": "Category A",
            "lots_count": 2,
        },
        {
            "game_id": 20,
            "subcategory_ids": [201],
            "title": "Category B",
            "lots_count": 1,
        },
        {
            "game_id": 30,
            "subcategory_ids": [301],
            "title": "Category C",
            "lots_count": 3,
        },
    ]


def _prepare_scheduler(monkeypatch, sync_session):
    session = sync_session()
    try:
        session.add(User(id=90001, username="owner"))
        session.flush()
        account = FunPayAccount(
            user_id=90001,
            username="seller",
            golden_key_encrypted="secret-reference",
        )
        session.add(account)
        session.flush()
        session.add(AccountSettings(
            account_id=account.id,
            auto_raise_enabled=True,
        ))
        session.add(WorkerState(account_id=account.id))
        session.commit()
        account_id = account.id
    finally:
        session.close()

    @contextmanager
    def session_context():
        current = sync_session()
        try:
            yield current
            current.commit()
        except Exception:
            current.rollback()
            raise
        finally:
            current.close()

    clock = {"now": datetime(2026, 8, 3, 12, 0, tzinfo=auto_raise._now_msk().tzinfo)}
    notification = Mock()
    monkeypatch.setattr(auto_raise, "get_session_sync", session_context)
    monkeypatch.setattr(auto_raise, "_now_msk", lambda: clock["now"])
    monkeypatch.setattr(auto_raise, "_REQUEST_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(
        auto_raise,
        "format_lot_raised_notification",
        lambda **kwargs: (str(kwargs), None),
    )
    monkeypatch.setattr(auto_raise, "send_notification", notification)

    fp_account = Mock(username="seller")
    fp_account.get_categories.return_value = _categories()
    manager = SimpleNamespace(bot=object())
    stop_event = threading.Event()
    return account_id, clock, fp_account, manager, stop_event, notification


def _run(account_id, fp_account, manager, stop_event):
    return auto_raise._one_iteration_sync(
        manager,
        account_id,
        fp_account,
        90001,
        stop_event,
    )


def test_scheduler_saves_each_success_and_individual_wait(
    monkeypatch,
    sync_session,
):
    account_id, clock, fp_account, manager, stop_event, notification = (
        _prepare_scheduler(monkeypatch, sync_session)
    )
    fp_account.raise_lots.side_effect = [
        {"success": True},
        {"success": False, "wait_time": 3600, "error": "wait"},
        {"success": True},
    ]

    wait = _run(account_id, fp_account, manager, stop_event)

    session = sync_session()
    try:
        logs = session.query(RaiseLog).filter_by(account_id=account_id).all()
        states = {
            row.category_name: row
            for row in session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id)
            .all()
        }
        worker = session.query(WorkerState).filter_by(account_id=account_id).one()
        assert len(logs) == 2
        assert states["Category A"].last_result == "raised"
        assert states["Category A"].next_attempt_at == (
            clock["now"] + timedelta(seconds=600)
        ).replace(tzinfo=None)
        assert states["Category B"].last_result == "waiting"
        assert states["Category B"].last_wait_seconds == 3605
        assert states["Category C"].last_result == "raised"
        assert worker.last_raise_time is not None
        assert worker.next_raise_time == (
            clock["now"] + timedelta(seconds=600)
        ).replace(tzinfo=None)
    finally:
        session.close()

    assert wait == 600
    assert fp_account.raise_lots.call_count == 3
    notification.assert_called_once()


def test_scheduler_persists_exact_wait_on_success_and_zero(monkeypatch, sync_session):
    account_id, clock, fp_account, manager, stop_event, _ = _prepare_scheduler(monkeypatch, sync_session)
    fp_account.raise_lots.side_effect = [
        {"success": True, "wait_time": 2731},
        {"success": False, "wait_time": 0},
        {"success": False, "wait_time": 17},
    ]
    _run(account_id, fp_account, manager, stop_event)
    session = sync_session()
    try:
        rows = session.query(AutoRaiseCategoryState).filter_by(account_id=account_id).all()
        assert {r.category_name: r.last_wait_seconds for r in rows} == {
            "Category A": 2736, "Category B": 5, "Category C": 22,
        }
    finally:
        session.close()


def test_rate_limit_preserves_success_and_resumes_unprocessed_categories(
    monkeypatch,
    sync_session,
):
    account_id, clock, fp_account, manager, stop_event, notification = (
        _prepare_scheduler(monkeypatch, sync_session)
    )
    fp_account.raise_lots.side_effect = [
        {"success": True},
        RuntimeError("429 Too Many Requests"),
    ]

    first_wait = _run(account_id, fp_account, manager, stop_event)

    session = sync_session()
    try:
        assert session.query(RaiseLog).filter_by(account_id=account_id).count() == 1
        worker = session.query(WorkerState).filter_by(account_id=account_id).one()
        assert worker.auto_raise_rate_limit_streak == 1
        assert worker.auto_raise_rate_limit_until == (
            clock["now"] + timedelta(seconds=300)
        ).replace(tzinfo=None)
    finally:
        session.close()
    assert first_wait == 300

    clock["now"] += timedelta(seconds=300)
    fp_account.raise_lots.reset_mock()
    fp_account.raise_lots.side_effect = [
        {"success": False, "wait_time": 1200, "error": "wait"},
        {"success": False, "wait_time": 1200, "error": "wait"},
    ]

    _run(account_id, fp_account, manager, stop_event)

    called_game_ids = [call.args[0] for call in fp_account.raise_lots.call_args_list]
    assert called_game_ids == [30, 20]
    assert 10 not in called_game_ids
    session = sync_session()
    try:
        worker = session.query(WorkerState).filter_by(account_id=account_id).one()
        assert worker.auto_raise_rate_limit_streak == 0
        assert worker.auto_raise_rate_limit_until is None
    finally:
        session.close()
    notification.assert_called_once()


def test_scheduler_does_not_retry_category_before_funpay_wait_expires(
    monkeypatch,
    sync_session,
):
    account_id, clock, fp_account, manager, stop_event, _ = _prepare_scheduler(
        monkeypatch,
        sync_session,
    )
    fp_account.raise_lots.side_effect = [
        {"success": False, "wait_time": 3600, "error": "wait"},
        {"success": False, "wait_time": 3600, "error": "wait"},
        {"success": False, "wait_time": 3600, "error": "wait"},
    ]
    _run(account_id, fp_account, manager, stop_event)
    assert fp_account.raise_lots.call_count == 3

    clock["now"] += timedelta(seconds=600)
    fp_account.raise_lots.reset_mock()
    _run(account_id, fp_account, manager, stop_event)
    fp_account.raise_lots.assert_not_called()

    clock["now"] += timedelta(seconds=3005)
    fp_account.raise_lots.side_effect = [
        {"success": False, "wait_time": 7200, "error": "wait"},
        {"success": False, "wait_time": 7200, "error": "wait"},
        {"success": False, "wait_time": 7200, "error": "wait"},
    ]
    _run(account_id, fp_account, manager, stop_event)
    assert fp_account.raise_lots.call_count == 3


def test_rate_limit_backoff_increases_and_survives_next_iteration(
    monkeypatch,
    sync_session,
):
    account_id, clock, fp_account, manager, stop_event, _ = _prepare_scheduler(
        monkeypatch,
        sync_session,
    )
    fp_account.raise_lots.side_effect = RuntimeError("429")
    assert _run(account_id, fp_account, manager, stop_event) == 300

    clock["now"] += timedelta(seconds=300)
    assert _run(account_id, fp_account, manager, stop_event) == 900

    session = sync_session()
    try:
        worker = session.query(WorkerState).filter_by(account_id=account_id).one()
        assert worker.auto_raise_rate_limit_streak == 2
        assert worker.auto_raise_rate_limit_until == (
            clock["now"] + timedelta(seconds=900)
        ).replace(tzinfo=None)
    finally:
        session.close()


def test_disabled_scheduler_makes_no_funpay_requests(
    monkeypatch,
    sync_session,
):
    account_id, _, fp_account, manager, stop_event, _ = _prepare_scheduler(
        monkeypatch,
        sync_session,
    )
    session = sync_session()
    try:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).one()
        settings.auto_raise_enabled = False
        session.commit()
    finally:
        session.close()

    assert _run(account_id, fp_account, manager, stop_event) == 30
    fp_account.get_categories.assert_not_called()
    fp_account.raise_lots.assert_not_called()


def test_category_schedule_is_reused_after_worker_restart(
    monkeypatch,
    sync_session,
):
    account_id, clock, fp_account, manager, stop_event, _ = _prepare_scheduler(
        monkeypatch,
        sync_session,
    )
    fp_account.raise_lots.side_effect = [
        {"success": True},
        {"success": True},
        {"success": True},
    ]
    _run(account_id, fp_account, manager, stop_event)

    restarted_account = Mock(username="seller")
    restarted_account.get_categories.return_value = _categories()
    clock["now"] += timedelta(seconds=300)
    _run(account_id, restarted_account, manager, threading.Event())

    restarted_account.get_categories.assert_not_called()
    restarted_account.raise_lots.assert_not_called()


def test_category_payload_does_not_invent_lots_for_explicit_zero():
    payload = auto_raise._category_payload({
        "game_id": 10,
        "subcategory_ids": [102, 101, 101],
        "title": "Empty category",
        "lots_count": 0,
    })

    assert payload is not None
    assert payload["subcategory_ids"] == [101, 102]
    assert payload["lots_count"] == 0


def test_wait_values_are_rounded_up_and_malformed_values_use_safe_fallback():
    assert auto_raise._success_wait_seconds(None) == 600
    assert auto_raise._success_wait_seconds(0) == 600
    assert auto_raise._success_wait_seconds("12.1") == 18
    assert auto_raise._success_wait_seconds("nan") == 600
    assert auto_raise._response_wait_seconds(
        -1,
        fallback=300,
    ) == 300
    assert auto_raise._response_wait_seconds(
        "broken",
        fallback=300,
    ) == 300


def test_rate_limit_detection_uses_status_or_unambiguous_message():
    class RateLimitedError(RuntimeError):
        status_code = 429

    assert auto_raise._is_rate_limit_error(RateLimitedError("rejected"))
    assert auto_raise._is_rate_limit_error("Too Many Requests")
    assert auto_raise._is_rate_limit_error("HTTP 429")
    assert not auto_raise._is_rate_limit_error("lot 142900 was not found")


def test_restart_cancellation_is_not_recorded_as_raise_error(monkeypatch, sync_session, caplog):
    from funpay_api.exceptions import RequestCancelled

    account_id, clock, fp_account, manager, stop_event, notification = (
        _prepare_scheduler(monkeypatch, sync_session)
    )
    fp_account.raise_lots.side_effect = RequestCancelled("FunPay request cancelled before sending")

    with caplog.at_level("INFO", logger=auto_raise.logger.name):
        _run(account_id, fp_account, manager, stop_event)

    assert fp_account.raise_lots.call_count == 1
    session = sync_session()
    try:
        states = session.query(AutoRaiseCategoryState).filter_by(account_id=account_id).all()
        assert states
        assert all(row.last_result != "error" for row in states)
        assert all(
            row.next_attempt_at is None
            or row.next_attempt_at <= clock["now"].replace(tzinfo=None)
            for row in states
        )
    finally:
        session.close()
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
    assert any("прервано остановкой службы" in r.getMessage() for r in caplog.records)
    notification.assert_not_called()
