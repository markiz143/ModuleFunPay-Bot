import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone


from database.models import FunPayAccount, FunPayChatOutbox, User
from workers import funpay_chat_outbox as outbox


def _patch_session(monkeypatch, sync_session):
    @contextmanager
    def get_session():
        session = sync_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr(outbox, "get_session_sync", get_session)


def _account(sync_session) -> int:
    with sync_session() as session:
        session.add(User(id=7001, username="retry-test"))
        session.flush()
        account = FunPayAccount(
            user_id=7001,
            username="seller",
            golden_key_encrypted="encrypted",
        )
        session.add(account)
        session.commit()
        return int(account.id)


class _FakeFunPay:
    id = 42

    def __init__(self, *, ambiguous=False):
        self.messages = []
        self.send_calls = 0
        self.fail = True
        self.ambiguous = ambiguous

    def get_chat_history(self, _chat_id):
        return {"messages": list(self.messages)}

    def send_message(self, _chat_id, text, is_bot=False):
        del is_bot
        self.send_calls += 1
        if self.ambiguous:
            self.messages.append({
                "id": 101,
                "author_id": self.id,
                "text": text,
            })
            raise TimeoutError("response lost")
        if self.fail:
            raise RuntimeError("HTTP 400 refresh page")
        self.messages.append({
            "id": 101,
            "author_id": self.id,
            "text": text,
        })
        return {"success": True, "message_id": 101}


def test_failed_message_remains_pending_until_success(
    monkeypatch,
    sync_session,
):
    _patch_session(monkeypatch, sync_session)
    account_id = _account(sync_session)
    fp = _FakeFunPay()

    row_id = outbox.enqueue_chat_message(
        fp,
        account_id,
        99,
        "review_chat:ORDER1",
        "Спасибо за отзыв!",
    )
    assert outbox.deliver_chat_message(fp, account_id, outbox_id=row_id) is False

    with sync_session() as session:
        row = session.get(FunPayChatOutbox, row_id)
        assert row.status == "pending"
        assert row.attempts == 1
        row.next_attempt_at = datetime.now(timezone.utc)
        session.commit()

    fp.fail = False
    assert outbox.deliver_chat_message(fp, account_id, outbox_id=row_id) is True
    assert fp.send_calls == 2

    outbox.send_chat_message_reliably(
        fp,
        account_id,
        99,
        "review_chat:ORDER1",
        "Спасибо за отзыв!",
    )
    assert fp.send_calls == 2

    with sync_session() as session:
        row = session.get(FunPayChatOutbox, row_id)
        assert row.status == "sent"
        assert row.sent_message_id == 101


def test_ambiguous_failure_is_verified_before_retry(
    monkeypatch,
    sync_session,
):
    _patch_session(monkeypatch, sync_session)
    account_id = _account(sync_session)
    fp = _FakeFunPay(ambiguous=True)

    row_id = outbox.enqueue_chat_message(
        fp,
        account_id,
        100,
        "ark_review_bonus:ORDER2",
        "+1 час за отзыв",
    )
    assert outbox.deliver_chat_message(fp, account_id, outbox_id=row_id) is True
    assert fp.send_calls == 1

    with sync_session() as session:
        row = session.get(FunPayChatOutbox, row_id)
        assert row.status == "sent"
        assert row.sent_message_id == 101


def test_timeout_without_delivery_stays_pending_until_success(
    monkeypatch,
    sync_session,
):
    _patch_session(monkeypatch, sync_session)
    account_id = _account(sync_session)
    fp = _FakeFunPay()

    def timeout(*_args, **_kwargs):
        fp.send_calls += 1
        raise TimeoutError("request timed out before a response")

    monkeypatch.setattr(fp, "send_message", timeout)
    row_id = outbox.enqueue_chat_message(
        fp,
        account_id,
        100,
        "review_chat:ORDER_TIMEOUT",
        "Спасибо за отзыв!",
    )
    assert outbox.deliver_chat_message(fp, account_id, outbox_id=row_id) is False

    with sync_session() as session:
        row = session.get(FunPayChatOutbox, row_id)
        assert row.status == "pending"
        assert row.attempts == 1
        assert "timed out" in row.last_error


def test_retry_schedule_never_exhausts_attempts():
    assert outbox._retry_delay(1) == 2
    assert outbox._retry_delay(10_000) == 300


def test_restart_recovers_sending_rows(monkeypatch, sync_session):
    _patch_session(monkeypatch, sync_session)
    account_id = _account(sync_session)
    fp = _FakeFunPay()
    row_id = outbox.enqueue_chat_message(
        fp,
        account_id,
        101,
        "review_chat:ORDER3",
        "Сообщение",
    )
    with sync_session() as session:
        row = session.get(FunPayChatOutbox, row_id)
        row.status = "sending"
        session.commit()

    assert outbox.recover_sending_messages(account_id) == 1
    with sync_session() as session:
        assert session.get(FunPayChatOutbox, row_id).status == "pending"


def test_worker_survives_unexpected_delivery_failure(monkeypatch):
    stop_event = asyncio.Event()
    calls = []

    def recover(_account_id):
        return 0

    def deliver(_fp_account, account_id):
        calls.append(account_id)
        if len(calls) == 1:
            raise RuntimeError("temporary database failure")
        stop_event.set()
        return True

    monkeypatch.setattr(outbox, "recover_sending_messages", recover)
    monkeypatch.setattr(outbox, "deliver_chat_message", deliver)
    monkeypatch.setattr(outbox, "_IDLE_SECONDS", 0)

    asyncio.run(
        outbox.funpay_chat_outbox_loop(
            manager=None,
            account_id=77,
            fp_account=object(),
            user_id=1,
            stop_event=stop_event,
        )
    )
    assert calls == [77, 77]
