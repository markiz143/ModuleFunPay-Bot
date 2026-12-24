import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from funpay_api.account import Account, RUNNER_MAX_CHAT_NODES, RUNNER_MAX_OBJECTS
from funpay_api.exceptions import RequestError
from funpay_api.runner import Runner


@pytest.mark.parametrize("request_method, expected", [("get", True), ("post", False)])
def test_funpay_requests_never_follow_mutating_post_redirects(request_method, expected):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._session.request = Mock(return_value=SimpleNamespace(
        status_code=307,
        url="https://funpay.com/redirected",
        text="",
        headers={},
    ))

    account.method(request_method, "runner/", payload={})

    assert account._session.request.call_count == 1
    assert account._session.request.call_args.kwargs["allow_redirects"] is expected


def test_runner_requests_are_serialized_per_account(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    first_request_entered = threading.Event()
    release_first_request = threading.Event()
    calls_guard = threading.Lock()
    calls = 0
    active_requests = 0
    max_active_requests = 0

    def fake_method(*_args, **_kwargs):
        nonlocal calls, active_requests, max_active_requests
        with calls_guard:
            calls += 1
            call_number = calls
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
        if call_number == 1:
            first_request_entered.set()
            assert release_first_request.wait(timeout=2)
        time.sleep(0.02)
        with calls_guard:
            active_requests -= 1
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(account, "method", fake_method)
    payload = {"objects": [], "request": False}
    first = threading.Thread(target=account.runner_request, args=(payload,))
    second = threading.Thread(target=account.runner_request, args=(payload,))

    first.start()
    assert first_request_entered.wait(timeout=1)
    second.start()
    time.sleep(0.05)

    assert calls == 1
    assert max_active_requests == 1

    release_first_request.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert calls == 2
    assert max_active_requests == 1


def test_runner_request_does_not_mutate_caller_payload(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    sent_payloads = []

    def fake_method(_method, _url, _headers, payload, **_kwargs):
        sent_payloads.append(payload)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(account, "method", fake_method)
    payload = {"objects": [{"type": "chat_bookmarks"}], "request": False}

    account.runner_request(payload)

    assert payload == {"objects": [{"type": "chat_bookmarks"}], "request": False}
    assert isinstance(sent_payloads[0]["objects"], str)
    assert "csrf_token" in sent_payloads[0]


def test_runner_update_request_never_exceeds_funpay_object_limit(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._initiated = True
    account.id = 123
    captured = {}

    def fake_runner_request(payload):
        captured.update(payload)
        return SimpleNamespace(json=lambda: {"objects": []})

    monkeypatch.setattr(account, "runner_request", fake_runner_request)

    account.get_runner_updates("msg-tag", "order-tag", list(range(RUNNER_MAX_CHAT_NODES)))

    assert len(captured["objects"]) == RUNNER_MAX_OBJECTS


def test_runner_update_request_rejects_oversized_chat_batch(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._initiated = True
    account.id = 123
    monkeypatch.setattr(account, "runner_request", lambda _payload: None)

    with pytest.raises(ValueError, match="at most 8 chat nodes"):
        account.get_runner_updates(
            "msg-tag",
            "order-tag",
            list(range(RUNNER_MAX_CHAT_NODES + 1)),
        )


def test_runner_400_refreshes_session_and_retries_read_once(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._initiated = True
    account.id = 123
    attempts = 0
    refresh_flags = []

    def fake_runner_request(_payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RequestError("Ошибка 400: cookie устарела")
        return SimpleNamespace(json=lambda: {"objects": [{"type": "chat_bookmarks"}]})

    def fake_get(update_phpsessid=False):
        refresh_flags.append(update_phpsessid)
        return account

    monkeypatch.setattr(account, "runner_request", fake_runner_request)
    monkeypatch.setattr(account, "get", fake_get)

    result = account.get_runner_updates("msg-tag", "order-tag")

    assert attempts == 2
    assert refresh_flags == [True]
    assert result["objects"] == [{"type": "chat_bookmarks"}]


def test_runner_non_400_error_is_not_retried(monkeypatch):
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._initiated = True
    account.id = 123
    refresh_flags = []

    monkeypatch.setattr(
        account,
        "runner_request",
        lambda _payload: (_ for _ in ()).throw(RequestError("Ошибка 429")),
    )
    monkeypatch.setattr(account, "get", lambda update_phpsessid=False: refresh_flags.append(update_phpsessid))

    with pytest.raises(RequestError, match="429"):
        account.get_runner_updates("msg-tag", "order-tag")

    assert refresh_flags == []


def test_changed_chat_histories_are_batched_by_runner_capacity():
    requested_batches = []

    class FakeAccount:
        id = 999

        @staticmethod
        def get_runner_updates(**kwargs):
            requested_batches.append(kwargs["chat_ids"])
            return {"objects": []}

    runner = Runner(FakeAccount())
    runner._first_request = False
    contacts = "".join(
        (
            f'<a class="contact-item" data-id="{chat_id}" data-node-msg="1">'
            f'<div class="media-user-name">Chat {chat_id}</div></a>'
        )
        for chat_id in range(17)
    )

    runner._parse_chat_updates({"tag": "new-tag", "data": {"html": contacts}})

    assert [len(batch) for batch in requested_batches] == [8, 8, 1]
    assert all(len(batch) <= RUNNER_MAX_CHAT_NODES for batch in requested_batches)


def test_automatic_send_registers_exact_message_id_with_runner():
    account = Account(
        "golden",
        proxy={"http": "http://proxy", "https": "http://proxy"},
    )
    account._initiated = True
    account.id = 999
    runner = Runner(account)
    marked_text = f"{account._bot_character}Автоответ"
    account.runner_request = Mock(return_value=SimpleNamespace(json=lambda: {
        "objects": [{
            "type": "chat_node",
            "data": {
                "messages": [{
                    "id": 321,
                    "author": 999,
                    "html": f'<div class="chat-msg-text">{marked_text}</div>',
                }],
            },
        }],
    }))

    result = account.send_message(77, "Автоответ", is_bot=True)

    assert result["ordered_message_id"] == 321
    assert runner._bot_message_ids == {77: [321]}

    account.runner_request = Mock(return_value=SimpleNamespace(json=lambda: {
        "objects": [{
            "type": "chat_node",
            "data": {
                "messages": [{
                    "id": 322,
                    "author": 999,
                    "html": '<a class="chat-img-link"><img alt="image"></a>',
                }],
            },
        }],
    }))

    image_result = account.send_image(77, 123)

    assert image_result["ordered_message_id"] == 322
    assert runner._bot_message_ids == {77: [321, 322]}


def test_runner_poll_propagates_connection_error():
    account = SimpleNamespace()

    def fail_poll(**_kwargs):
        raise RequestError("Ошибка 400: cookie устарела")

    account.get_runner_updates = fail_poll
    runner = Runner(account)

    with pytest.raises(RequestError, match="cookie устарела"):
        runner.poll()
