import threading
from types import SimpleNamespace

import pytest

from funpay_api.account import Account
from funpay_api.exceptions import RequestError

STALE = 'Ошибка 400: {"msg":"Обновите страницу и повторите попытку.","error":1}'


def _account():
    account = Account.__new__(Account)
    account.id = 1
    account.csrf_token = "old"
    account._runner_request_lock = threading.RLock()
    return account


def test_stale_session_is_refreshed_and_request_repeated_once():
    account = _account()
    sent = []

    def method(_verb, _path, _headers, payload, **_kwargs):
        sent.append(payload["csrf_token"])
        if len(sent) == 1:
            raise RequestError(STALE)
        return SimpleNamespace(ok=True)

    def refresh():
        account.csrf_token = "fresh"
        return account

    account.method = method
    account.get = refresh

    assert account.runner_request({"objects": [], "request": {"action": "chat_message"}}).ok
    assert sent == ["old", "fresh"]


def test_other_errors_are_not_retried():
    account = _account()
    calls = []

    def method(*_args, **_kwargs):
        calls.append(1)
        raise RequestError("Ошибка 500: server")

    account.method = method
    account.get = lambda: pytest.fail("must not refresh for other errors")

    with pytest.raises(RequestError):
        account.runner_request({"objects": [], "request": {}})
    assert calls == [1]
