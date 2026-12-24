import pytest

from funpay_api import account as account_module
from funpay_api.account import Account
from funpay_api.exceptions import RequestError


class _Account(Account):
    is_initiated = True


def _account(monkeypatch, answers):
    acc = _Account.__new__(_Account)
    acc.csrf_token = "t"
    calls = {"fields": 0, "save": 0}

    def get_lot_fields(lot_id, raise_errors=False):
        calls["fields"] += 1
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    class Resp:
        def json(self):
            return {}

    def method(*args, **kwargs):
        calls["save"] += 1
        return Resp()

    monkeypatch.setattr(acc, "get_lot_fields", get_lot_fields, raising=False)
    monkeypatch.setattr(acc, "method", method, raising=False)
    monkeypatch.setattr(account_module.time, "sleep", lambda seconds: None)
    return acc, calls


def test_429_is_retried_and_then_the_lot_is_really_deleted(monkeypatch):
    acc, calls = _account(monkeypatch, [
        RequestError("Ошибка получения полей лота 1: Ошибка 429: <html>"),
        {"fields": {}, "offer_id": 1, "node_id": 5},
    ])
    assert acc.delete_lot(1) is True
    assert calls == {"fields": 2, "save": 1}


def test_persistent_429_raises_instead_of_pretending_the_lot_is_gone(monkeypatch):
    acc, calls = _account(monkeypatch, [RequestError("Ошибка 429")] * 3)
    with pytest.raises(RequestError):
        acc.delete_lot(1)
    assert calls["save"] == 0


def test_real_not_found_page_still_counts_as_deleted(monkeypatch):
    acc, calls = _account(monkeypatch, [None])
    assert acc.delete_lot(1) is True and calls["save"] == 0
