from types import SimpleNamespace

import pytest

from funpay_api.exceptions import ProxyError, RequestError
from telegram.handlers import notification_callbacks as nc

NO_CONNECTION = ProxyError("Ошибка прокси: Max retries exceeded (Caused by ProxyError('Unable to connect to proxy'))")
READ_TIMEOUT = RequestError("Ошибка запроса: HTTPSConnectionPool(host='funpay.com', port=443): Read timed out.")


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(nc.time, "sleep", lambda _s: None)


def _account(send_results, history=None):
    calls = {"send": 0, "history": 0}

    def send_message(chat_id, text):
        calls["send"] += 1
        result = send_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get_chat_history(chat_id):
        calls["history"] += 1
        return history or {"messages": []}

    return SimpleNamespace(id=10, send_message=send_message, get_chat_history=get_chat_history), calls


def test_no_connection_is_resent():
    fp, calls = _account([NO_CONNECTION, {"success": True}])
    assert nc._send_message_reliably(fp, 1, "hi")["success"]
    assert calls == {"send": 2, "history": 0}


def test_timeout_after_delivery_is_not_sent_twice():
    fp, calls = _account(
        [READ_TIMEOUT],
        history={"messages": [{"author_id": 10, "text": "hi"}]},
    )
    assert nc._send_message_reliably(fp, 1, "hi")["success"]
    assert calls["send"] == 1


def test_timeout_without_delivery_is_resent():
    fp, calls = _account([READ_TIMEOUT, {"success": True}], history={"messages": [{"author_id": 99, "text": "hi"}]})
    assert nc._send_message_reliably(fp, 1, "hi")["success"]
    assert calls["send"] == 2


def test_unverifiable_timeout_reports_unknown_instead_of_resending():
    fp, _ = _account([READ_TIMEOUT, {"success": True}])

    def broken_history(_chat_id):
        raise NO_CONNECTION

    fp.get_chat_history = broken_history
    with pytest.raises(nc.MessageDeliveryUnknown):
        nc._send_message_reliably(fp, 1, "hi")


def test_other_errors_are_not_retried():
    fp, calls = _account([RequestError("Ошибка отправки сообщения: chat closed")])
    with pytest.raises(RequestError):
        nc._send_message_reliably(fp, 1, "hi")
    assert calls["send"] == 1


def test_history_retries_network_failures():
    attempts = []

    def get_chat_history(_chat_id):
        attempts.append(1)
        if len(attempts) < 3:
            raise READ_TIMEOUT
        return {"messages": []}

    fp = SimpleNamespace(get_chat_history=get_chat_history)
    assert nc._chat_history_retry(fp, 1) == {"messages": []}
    assert len(attempts) == 3
