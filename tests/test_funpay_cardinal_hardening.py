from types import SimpleNamespace

import pytest

from funpay_api.account import Account, strip_invisible_suffix
from funpay_api.exceptions import AuthenticationError
from funpay_api.runner import Runner


class _HtmlResponse:
    def __init__(self, html: str):
        self.content = html.encode("utf-8")
        self.status_code = 200


class _JsonResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def json(self):
        return self._payload


@pytest.mark.parametrize("header", ["Мои продажи", "Мої продажі", "My sales"])
def test_get_sales_accepts_real_sales_headers(header):
    account = Account("golden")
    account.method = lambda *args, **kwargs: _HtmlResponse(
        f"""
        <html><body>
          <div class="user-link-name">seller</div>
          <h1 class="page-header page-header-no-hr">{header}</h1>
        </body></html>
        """
    )

    assert account.get_sales() == []


def test_get_sales_rejects_login_or_antibot_page_with_http_200():
    account = Account("golden")
    account.method = lambda *args, **kwargs: _HtmlResponse(
        "<html><body><form id='login-form'></form></body></html>"
    )

    with pytest.raises(AuthenticationError):
        account.get_sales()


def test_order_snapshot_retries_truncated_response_and_keeps_previous_state(monkeypatch):
    snapshots = [
        [{"order_id": "A", "status": "paid"}],
        [{"order_id": "A", "status": "paid"}],
        [{"order_id": "A", "status": "paid"}],
    ]
    runner = SimpleNamespace(
        _last_order_tag=None,
        _first_request=False,
        _saved_orders={"A": "paid", "B": "closed"},
        account=SimpleNamespace(get_sales=lambda max_count: snapshots.pop(0)),
    )
    sleeps = []
    monkeypatch.setattr("funpay_api.runner.time.sleep", sleeps.append)

    events = Runner._parse_order_updates(runner, {})

    assert events == []
    assert runner._saved_orders == {"A": "paid", "B": "closed"}
    assert sleeps == [0.25, 0.5]


def test_order_snapshot_uses_successful_retry_without_false_new_events(monkeypatch):
    snapshots = [
        [{"order_id": "A", "status": "paid"}],
        [
            {"order_id": "A", "status": "paid"},
            {"order_id": "B", "status": "closed"},
        ],
    ]
    runner = SimpleNamespace(
        _last_order_tag=None,
        _first_request=False,
        _saved_orders={"A": "paid", "B": "closed"},
        account=SimpleNamespace(get_sales=lambda max_count: snapshots.pop(0)),
    )
    monkeypatch.setattr("funpay_api.runner.time.sleep", lambda _seconds: None)

    assert Runner._parse_order_updates(runner, {}) == []
    assert runner._saved_orders == {"A": "paid", "B": "closed"}


def test_strip_invisible_suffix_removes_only_trailing_format_characters():
    assert strip_invisible_suffix("hello\u200b \u2060") == "hello"
    assert strip_invisible_suffix("hel\u200blo") == "hel\u200blo"


def test_chat_history_recovers_each_moderator_name_without_misnaming_interlocutor():
    def message(message_id, author_id, text, author_name=None):
        name_html = (
            f'<div class="media-user-name"><a>{author_name}</a></div>'
            if author_name is not None
            else ""
        )
        return {
            "id": message_id,
            "author": author_id,
            "html": (
                f'{name_html}<div class="chat-msg-text">{text}</div>'
                '<div class="chat-msg-date">12:00</div>'
            ),
        }

    payload = {
        "chat": {
            "node": {"name": "users-10-20", "silent": False},
            "messages": [
                message(1, 30, "first staff reply", "ModeratorOne"),
                message(2, 20, "buyer reply", "Buyer"),
                message(3, 30, "second staff reply"),
                message(9, 30, "blank staff name", ""),
                message(4, 40, "earlier second staff reply"),
                message(5, 40, "named second staff reply", "ModeratorTwo"),
                message(6, 40, "later second staff reply"),
                message(7, 10, "seller reply", "MustNotBeUsed"),
                message(8, 0, "system reply", "System"),
            ],
        }
    }

    def api_method(*_args, **_kwargs):
        return _JsonResponse(payload)

    account = SimpleNamespace(
        is_initiated=True,
        id=10,
        _bot_character="!",
        method=api_method,
    )

    history = Account.get_chat_history(account, "users-10-20")

    assert history["interlocutor_id"] == 20
    assert history["interlocutor_username"] == "Buyer"
    assert [item["author_name"] for item in history["messages"]] == [
        "ModeratorOne",
        "Buyer",
        "ModeratorOne",
        "ModeratorOne",
        "ModeratorTwo",
        "ModeratorTwo",
        "ModeratorTwo",
        None,
        "System",
    ]
