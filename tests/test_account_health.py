from contextlib import contextmanager

from database.models import AccountStatus, FunPayAccount, User, WorkerState
from funpay_api.exceptions import ProxyError, RequestError


def test_plain_404_requires_confirmation():
    from workers.account_health import is_definitive_account_error

    assert is_definitive_account_error(RequestError("Ошибка 404")) is False


def test_describe_account_error_404():
    from workers.account_health import describe_account_error

    event_type, reason = describe_account_error(RequestError("Ошибка 404"))

    assert event_type == "account_down"
    assert reason == "Аккаунт недоступен."


def test_describe_account_error_proxy():
    from workers.account_health import describe_account_error

    event_type, reason = describe_account_error(ProxyError("Connection refused"))

    assert event_type == "proxy_down"
    assert reason == "Прокси не смог установить соединение с FunPay."


def test_describe_account_error_timeout_is_human_readable():
    from workers.account_health import describe_account_error

    event_type, reason = describe_account_error(
        "SOCKSHTTPSConnectionPool(host='funpay.com'): Read timed out"
    )

    assert event_type == "proxy_down"
    assert reason == "FunPay не ответил вовремя через подключённый прокси."
    assert "ConnectionPool" not in reason


def test_mark_account_unavailable_sets_error_status(sync_session, monkeypatch):
    from workers.account_health import mark_account_unavailable

    @contextmanager
    def fake_get_session_sync():
        session = sync_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr("workers.account_health.get_session_sync", fake_get_session_sync)

    session = sync_session()
    session.add(User(id=123, username="seller"))
    session.flush()
    session.add(
        FunPayAccount(
            id=1,
            user_id=123,
            username="SellerName",
            golden_key_encrypted="encrypted",
            status=AccountStatus.ACTIVE,
        )
    )
    session.commit()
    session.close()

    reason = mark_account_unavailable(
        account_id=1,
        user_id=123,
        account_name="SellerName",
        bot=None,
        error=RequestError("Ошибка 404"),
    )

    session = sync_session()
    account = session.query(FunPayAccount).filter_by(id=1).one()
    state = session.query(WorkerState).filter_by(account_id=1).one()

    assert account.status == AccountStatus.ERROR
    assert account.status_message == reason
    assert account.status_message == "Аккаунт недоступен."
    assert state.is_running is False
    session.close()


def test_transient_unavailability_preserves_live_worker_state(sync_session, monkeypatch):
    from workers.account_health import mark_account_unavailable

    @contextmanager
    def fake_get_session_sync():
        session = sync_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr("workers.account_health.get_session_sync", fake_get_session_sync)

    session = sync_session()
    session.add(User(id=124, username="seller2"))
    session.add(
        FunPayAccount(
            id=2,
            user_id=124,
            username="SellerTwo",
            golden_key_encrypted="encrypted",
            status=AccountStatus.ACTIVE,
        )
    )
    session.add(WorkerState(account_id=2, is_running=True))
    session.commit()
    session.close()

    mark_account_unavailable(
        account_id=2,
        user_id=124,
        account_name="SellerTwo",
        bot=None,
        error=TimeoutError("temporary timeout"),
        workers_stopped=False,
    )

    session = sync_session()
    account = session.query(FunPayAccount).filter_by(id=2).one()
    state = session.query(WorkerState).filter_by(account_id=2).one()
    assert account.status == AccountStatus.ERROR
    assert state.is_running is True
    session.close()


def test_recovery_after_outage_sends_account_restored_once(sync_session, monkeypatch):
    import workers.account_health as health
    import workers.notification_sender as sender

    @contextmanager
    def fake_get_session_sync():
        session = sync_session()
        try:
            yield session
            session.commit()
        finally:
            session.close()

    monkeypatch.setattr(health, "get_session_sync", fake_get_session_sync)
    monkeypatch.setattr("services.timezone_defaults.account_now",
                        lambda account_id: __import__("datetime").datetime(2026, 12, 19, 12, 0))
    sent = []
    monkeypatch.setattr(sender, "send_notification", lambda bot, user_id, account_id, event, *a, **k: sent.append(event))
    session = sync_session()
    session.add(User(id=123, username="seller"))
    session.flush()
    session.add(FunPayAccount(id=1, user_id=123, username="SellerName", golden_key_encrypted="x",
                              status=AccountStatus.ERROR))
    session.commit()
    session.close()

    assert health.mark_account_available(1, bot=object(), user_id=123) is True
    assert sent == ["account_restored"]
    assert health.mark_account_available(1, bot=object(), user_id=123) is False
    assert sent == ["account_restored"]


def test_self_healing_errors_are_not_reported_at_once():
    from workers.account_health import is_definitive_account_error, is_self_healing_error
    from workers.account_poller import (
        ACCOUNT_DOWN_AFTER_ERRORS,
        BENIGN_DOWN_AFTER_ERRORS,
        DEFINITIVE_DOWN_AFTER_ERRORS,
    )

    assert is_self_healing_error(RequestError("Ошибка 429 Too Many Requests"))
    assert is_self_healing_error("Ошибка 400. Обновите страницу")
    assert not is_self_healing_error(ProxyError("Connection refused"))
    assert is_definitive_account_error("Невалидный golden_key")
    assert DEFINITIVE_DOWN_AFTER_ERRORS < ACCOUNT_DOWN_AFTER_ERRORS < BENIGN_DOWN_AFTER_ERRORS
