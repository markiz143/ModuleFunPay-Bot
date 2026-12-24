from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from database.models import AccountStatus, FunPayAccount, User
from funpay_api.exceptions import AuthenticationError, ProxyError, RequestError


@pytest.fixture
def outage_notifications(sync_session, monkeypatch):
    from workers import account_health, notification_sender

    @contextmanager
    def session_context():
        with sync_session() as session:
            with session.begin():
                yield session

    monkeypatch.setattr(account_health, "get_session_sync", session_context)
    send = Mock()
    monkeypatch.setattr(notification_sender, "send_notification", send)
    with session_context() as session:
        session.add(User(id=123, username="seller"))
        session.flush()
        for account_id in (1, 2):
            session.add(FunPayAccount(
                id=account_id,
                user_id=123,
                username=f"Seller{account_id}",
                golden_key_encrypted="encrypted",
                status=AccountStatus.ACTIVE,
            ))

    def report(error, account_id=1):
        return account_health.mark_account_unavailable(
            account_id=account_id,
            user_id=123,
            account_name=f"Seller{account_id}",
            bot=object(),
            error=error,
        )

    return report, send, session_context


@pytest.mark.parametrize("error", [
    AuthenticationError("Невалидный golden_key"),
    ProxyError("Connection refused"),
])
def test_periodic_checks_do_not_repeat_outage_notification(outage_notifications, error):
    report, send, session_context = outage_notifications
    reason = report(error)
    send.assert_called_once()

    for _ in range(4):
        with session_context() as session:
            account = session.get(FunPayAccount, 1)
            account.status_message = "Аккаунт недоступен."
        report(error)

    send.assert_called_once()
    with session_context() as session:
        account = session.get(FunPayAccount, 1)
        assert account.status == AccountStatus.ERROR
        assert account.status_message == reason


def test_changed_error_type_does_not_start_a_new_outage(outage_notifications):
    report, send, session_context = outage_notifications
    report(AuthenticationError("Невалидный golden_key"))
    report(ProxyError("Connection refused"))
    latest_reason = report(RequestError("Ошибка 404"))

    send.assert_called_once()
    with session_context() as session:
        assert session.get(FunPayAccount, 1).status_message == latest_reason


def test_persisted_outage_stays_silent_on_worker_restart(outage_notifications):
    report, send, session_context = outage_notifications
    with session_context() as session:
        account = session.get(FunPayAccount, 1)
        account.status = AccountStatus.ERROR
        account.status_message = "Аккаунт недоступен."

    report(AuthenticationError("Невалидный golden_key"))

    send.assert_not_called()


def test_new_disconnect_after_recovery_notifies_once(outage_notifications):
    from workers.account_health import mark_account_available

    report, send, _ = outage_notifications
    error = AuthenticationError("Невалидный golden_key")
    report(error)
    report(error)
    mark_account_available(1)
    report(error)
    report(error)

    assert send.call_count == 2
    assert [call.args[3] for call in send.call_args_list] == [
        "account_down", "account_down",
    ]


def test_each_account_has_its_own_outage(outage_notifications):
    report, send, _ = outage_notifications
    error = AuthenticationError("Невалидный golden_key")
    report(error, account_id=1)
    report(error, account_id=2)
    report(error, account_id=1)
    report(error, account_id=2)

    assert [call.args[2] for call in send.call_args_list] == [1, 2]
