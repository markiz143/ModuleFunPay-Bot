import json
from contextlib import contextmanager
from unittest.mock import MagicMock

from database.models import AccountSettings, FunPayAccount
from funpay_api.runner import NewFeedbackEvent, OrderStatusChangedEvent
from telegram.handlers.settings import other
from workers import event_handlers


def _session_context(sync_session):
    @contextmanager
    def factory():
        session = sync_session()
        try:
            yield session
        finally:
            session.close()

    return factory


def _lock(acquired):
    @contextmanager
    def factory(*args, **kwargs):
        yield acquired

    return factory


def test_vacation_persists_and_restores_all_automations(
    sync_session,
    monkeypatch,
):
    original = {
        field: index % 2 == 0
        for index, field in enumerate(other._VACATION_AUTOMATION_FIELDS)
    }
    with sync_session() as session:
        settings = AccountSettings(account_id=1)
        for field, value in original.items():
            setattr(settings, field, value)
        session.add(settings)
        session.commit()

    monkeypatch.setattr(
        other,
        "get_session_sync",
        _session_context(sync_session),
    )

    other._persist_vacation_transition(1, True, True, [101, 102], {})

    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=1).one()
        assert settings.vacation_enabled is True
        assert json.loads(settings.vacation_saved_lots) == [101, 102]
        assert json.loads(settings.vacation_saved_automations) == original
        assert all(
            getattr(settings, field) is False
            for field in other._VACATION_AUTOMATION_FIELDS
        )

        manually_enabled = next(
            field for field, value in original.items() if value is False
        )
        setattr(settings, manually_enabled, True)
        session.commit()

    other._persist_vacation_transition(
        1,
        False,
        True,
        [101, 102],
        original,
    )

    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=1).one()
        assert settings.vacation_enabled is False
        assert json.loads(settings.vacation_saved_lots) == [101, 102]
        assert settings.vacation_saved_automations is None
        for field, value in original.items():
            expected = True if field == manually_enabled else value
            assert getattr(settings, field) is expected


def test_vacation_rolls_back_lots_after_partial_failure(
    sync_session,
    monkeypatch,
):
    with sync_session() as session:
        session.add(
            FunPayAccount(
                id=7,
                user_id=70,
                username="seller",
                golden_key_encrypted="encrypted",
            )
        )
        session.add(
            AccountSettings(
                account_id=7,
                vacation_enabled=False,
                vacation_deactivate_lots=True,
                vacation_pause_automations=False,
            )
        )
        session.commit()

    fp = MagicMock()
    fp.get_lots.return_value = [
        {"lot_id": 101, "active": True},
        {"lot_id": 102, "active": True},
    ]

    def set_lot_active(lot_id, active):
        if lot_id == 102 and active is False:
            raise RuntimeError("network secret")

    fp.set_lot_active.side_effect = set_lot_active
    encryption = MagicMock()
    encryption.decrypt.return_value = "golden-key"

    monkeypatch.setattr(other, "redis_lock", _lock(True))
    monkeypatch.setattr(
        other,
        "get_session_sync",
        _session_context(sync_session),
    )
    monkeypatch.setattr(other, "get_encryption_service", lambda: encryption)
    monkeypatch.setattr("funpay_api.account.Account", lambda **kwargs: fp)

    success, enabling, error = other._apply_vacation_transition(7)

    assert success is False
    assert enabling is True
    assert error == (
        "Не удалось изменить состояние лотов. "
        "Проверьте подключение к FunPay и попробуйте снова."
    )
    assert fp.set_lot_active.call_args_list == [
        ((101, False),),
        ((102, False),),
        ((101, True),),
    ]
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=7).one()
        assert settings.vacation_enabled is False


def test_vacation_exit_is_immediate_and_keeps_restore_queue(
    sync_session,
    monkeypatch,
):
    with sync_session() as session:
        session.add(
            FunPayAccount(
                id=8,
                user_id=80,
                username="seller",
                golden_key_encrypted="encrypted",
            )
        )
        session.add(
            AccountSettings(
                account_id=8,
                vacation_enabled=True,
                vacation_deactivate_lots=False,
                vacation_pause_automations=False,
                vacation_saved_lots=json.dumps([101, 102]),
                vacation_saved_automations=json.dumps({}),
            )
        )
        session.commit()

    fp = MagicMock()
    fp.get_lots.return_value = []
    encryption = MagicMock()
    encryption.decrypt.return_value = "golden-key"

    monkeypatch.setattr(other, "redis_lock", _lock(True))
    monkeypatch.setattr(
        other,
        "get_session_sync",
        _session_context(sync_session),
    )
    monkeypatch.setattr(other, "get_encryption_service", lambda: encryption)
    monkeypatch.setattr("funpay_api.account.Account", lambda **kwargs: fp)

    success, enabling, error = other._apply_vacation_transition(8)

    assert success is True
    assert enabling is False
    assert error is None
    fp.get_lots.assert_not_called()
    fp.set_lot_active.assert_not_called()
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=8).one()
        assert settings.vacation_enabled is False
        assert json.loads(settings.vacation_saved_lots) == [101, 102]


def test_vacation_cannot_restart_while_restore_queue_is_pending(
    sync_session,
    monkeypatch,
):
    with sync_session() as session:
        session.add(
            FunPayAccount(
                id=9,
                user_id=90,
                username="seller",
                golden_key_encrypted="encrypted",
            )
        )
        session.add(
            AccountSettings(
                account_id=9,
                vacation_enabled=False,
                vacation_deactivate_lots=True,
                vacation_pause_automations=False,
                vacation_saved_lots=json.dumps([101, 102]),
                vacation_saved_automations=json.dumps({}),
            )
        )
        session.commit()

    monkeypatch.setattr(other, "redis_lock", _lock(True))
    monkeypatch.setattr(
        other,
        "get_session_sync",
        _session_context(sync_session),
    )
    success, enabling, error = other._apply_vacation_transition(9)

    assert success is False
    assert enabling is True
    assert error == "Сначала дождитесь восстановления лотов после прошлого отпуска."
    with sync_session() as session:
        settings = session.query(AccountSettings).filter_by(account_id=9).one()
        assert settings.vacation_enabled is False
        assert json.loads(settings.vacation_saved_lots) == [101, 102]


def test_vacation_does_nothing_when_lock_is_busy(monkeypatch):
    monkeypatch.setattr(other, "redis_lock", _lock(False))
    session_factory = MagicMock()
    monkeypatch.setattr(other, "get_session_sync", session_factory)

    assert other._apply_vacation_transition(9) == (
        False,
        False,
        "Переключение уже выполняется.",
    )
    session_factory.assert_not_called()


def test_handle_event_forwards_skip_flag_to_status_and_feedback(monkeypatch):
    status_handler = MagicMock()
    feedback_handler = MagicMock()
    monkeypatch.setattr(
        event_handlers,
        "handle_order_status_changed",
        status_handler,
    )
    monkeypatch.setattr(
        event_handlers,
        "handle_new_feedback",
        feedback_handler,
    )

    status_event = OrderStatusChangedEvent(
        order_id="ORDER-1",
        buyer="buyer",
        lot_name="lot",
        price=100.0,
        old_status="paid",
        new_status="closed",
    )
    feedback_event = NewFeedbackEvent(
        chat_id=123,
        order_id="ORDER-1",
        buyer="buyer",
    )
    args = (MagicMock(), 1, 2, MagicMock())

    event_handlers.handle_event(
        *args,
        status_event,
        skip_auto_responses=True,
    )
    event_handlers.handle_event(
        *args,
        feedback_event,
        skip_auto_responses=True,
    )

    status_handler.assert_called_once_with(
        *args,
        status_event,
        skip_auto_responses=True,
    )
    feedback_handler.assert_called_once_with(
        *args,
        feedback_event,
        skip_auto_responses=True,
    )
