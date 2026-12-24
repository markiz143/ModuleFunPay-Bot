from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import requests

from funpay_api import account as funpay_account
from funpay_api.account import (
    Account,
    _proxy_protocol_candidates,
    parse_proxy,
    try_connect_with_proxy,
)
from funpay_api.exceptions import ProxyError
from services.account_errors import describe_validation_error
from services.account_service import AccountService


class FakeResponse:
    def __init__(self, status_code=200, url="https://funpay.com/"):
        self.status_code = status_code
        self.url = url
        self.text = (
            '<div class="user-link-name">seller</div>'
            '<a class="user-link-dropdown" href="https://funpay.com/users/123/"></a>'
        )
        self.elapsed = SimpleNamespace(total_seconds=lambda: 0.123)


@pytest.mark.asyncio
async def test_manual_proxy_check_retries_three_times_and_humanizes_error(monkeypatch):
    from funpay_api import account as funpay_account
    from services import encryption_service
    from telegram.handlers import accounts as accounts_handler

    account = SimpleNamespace(
        proxy_encrypted="proxy",
        golden_key_encrypted="golden-key",
    )
    monkeypatch.setattr(
        accounts_handler.AccountService,
        "get_account_by_id",
        AsyncMock(return_value=account),
    )
    monkeypatch.setattr(
        encryption_service,
        "get_encryption_service",
        lambda: SimpleNamespace(decrypt=lambda value: value),
    )
    monkeypatch.setattr(
        accounts_handler,
        "get_strings",
        lambda _user_id: SimpleNamespace(acc_not_found="Не найден"),
    )
    monkeypatch.setattr(
        accounts_handler.AccountKeyboards,
        "manage_proxy",
        lambda *_args, **_kwargs: None,
    )
    captured = {}

    def failed_check(*_args, **kwargs):
        captured.update(kwargs)
        return {"success": False, "error": "technical timeout"}

    monkeypatch.setattr(funpay_account, "try_connect_with_proxy", failed_check)
    edit_text = AsyncMock()
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=10),
        data="account_check_proxy:7",
        message=SimpleNamespace(edit_text=edit_text),
    )

    await accounts_handler._check_proxy_only(
        callback, SimpleNamespace(), SimpleNamespace()
    )

    assert captured["attempts"] == 3
    rendered = edit_text.await_args_list[-1].args[0]
    assert "Прокси не отвечает" in rendered
    assert "Не удалось подключить этот прокси." in rendered
    assert "FunPay не ответил вовремя" in rendered
    assert "technical timeout" not in rendered


def test_proxy_candidates_auto_detect_http_first():
    assert _proxy_protocol_candidates("203.0.113.20:8000:user:pass") == ["http", "socks5h"]


def test_parse_bare_proxy_as_http_by_default():
    proxy = parse_proxy("203.0.113.20:8000:user:pass")
    assert proxy["https"] == "http://user:pass@203.0.113.20:8000"


def test_parse_socks5_uses_remote_dns():
    proxy = parse_proxy("socks5://203.0.113.20:8000:user:pass")
    assert proxy["https"] == "socks5h://user:pass@203.0.113.20:8000"


def test_try_connect_with_proxy_saves_http_when_http_works(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(kwargs.get("proxies", {}).get("https"))
        if "api.ipify.org" in url:
            return SimpleNamespace(status_code=200, text="203.0.113.20")
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy("golden", "203.0.113.20:8000:user:pass")

    assert result["success"] is True
    assert result["protocol"] == "http"
    assert result["working_proxy"] == "http://user:pass@203.0.113.20:8000"
    assert calls[0] == "http://user:pass@203.0.113.20:8000"


def test_try_connect_with_proxy_falls_back_to_socks5(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        proxy_url = kwargs.get("proxies", {}).get("https")
        calls.append(proxy_url)
        if "api.ipify.org" in url:
            return SimpleNamespace(status_code=200, text="203.0.113.20")
        if proxy_url.startswith("http://"):
            raise requests.exceptions.ConnectionError("http refused")
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy("golden", "203.0.113.20:8000:user:pass")

    assert result["success"] is True
    assert result["protocol"] == "socks5h"
    assert result["working_proxy"] == "socks5h://user:pass@203.0.113.20:8000"
    assert calls[0].startswith("http://")
    assert calls[1].startswith("socks5h://")


def test_try_connect_with_proxy_retries_temporary_disconnect(monkeypatch):
    attempts = 0

    def fake_get(url, **kwargs):
        nonlocal attempts
        if "api.ipify.org" in url:
            return SimpleNamespace(status_code=200, text="203.0.113.10")
        attempts += 1
        if attempts < 3:
            raise requests.exceptions.ConnectionError("temporary disconnect")
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy("golden", "203.0.113.10:8000:user:pass")

    assert result["success"] is True
    assert result["protocol"] == "http"
    assert attempts == 3


def test_try_connect_with_proxy_retries_temporary_timeout(monkeypatch):
    attempts = 0
    request_timeouts = []

    def fake_get(url, **kwargs):
        nonlocal attempts
        if "api.ipify.org" in url:
            return SimpleNamespace(status_code=200, text="203.0.113.10")
        request_timeouts.append(kwargs["timeout"])
        attempts += 1
        if attempts == 1:
            raise requests.exceptions.ReadTimeout("temporary timeout")
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy(
        "golden",
        "http://user:pass@203.0.113.10:8000",
        timeout=8,
        attempts=2,
        ip_timeout=2,
    )

    assert result["success"] is True
    assert attempts == 2
    for timeout in request_timeouts:
        assert 0 < timeout.total <= 8


def test_saved_http_proxy_falls_back_to_socks5(monkeypatch):
    protocols = []

    def fake_get(url, **kwargs):
        if "api.ipify.org" in url:
            return SimpleNamespace(status_code=200, text="203.0.113.10")
        proxy_url = kwargs["proxies"]["https"]
        protocols.append(proxy_url.split(":", 1)[0])
        if proxy_url.startswith("http://"):
            raise requests.exceptions.ConnectionError("temporary HTTP failure")
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy(
        "golden",
        "http://user:pass@203.0.113.10:8000",
        timeout=20,
        attempts=1,
        ip_timeout=2,
    )

    assert result["success"] is True
    assert result["protocol"] == "socks5h"
    assert result["working_proxy"].startswith("socks5h://")
    assert protocols == ["http", "socks5h"]


def test_failed_network_check_is_marked_transient(monkeypatch):
    def fake_get(_url, **_kwargs):
        raise requests.exceptions.ReadTimeout("temporary timeout")

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy(
        "golden",
        "http://user:pass@host:8000",
        timeout=1,
        attempts=1,
        ip_timeout=1,
    )

    assert result["success"] is False
    assert result["transient"] is True


def test_try_connect_with_proxy_hides_protocol_errors(monkeypatch):
    def fake_get(_url, **kwargs):
        proxy_url = kwargs["proxies"]["https"]
        raise requests.exceptions.ConnectionError(f"blocked {proxy_url.split(':', 1)[0]}")

    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy("golden", "host:8000:user:pass")

    assert result["success"] is False
    assert result["error_code"] == "proxy_connect"
    assert "HTTP" not in result["error"]
    assert "SOCKS5" not in result["error"]


def test_proxy_200_without_authenticated_profile_is_not_success(monkeypatch):
    anonymous = FakeResponse()
    anonymous.text = '<html><title>FunPay</title><a href="/account/login">Войти</a></html>'
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: anonymous)

    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", attempts=1)

    assert result["success"] is False
    assert result["transport_ok"] is True
    assert result["error_code"] == "funpay_auth"


def test_proxy_200_with_unexpected_page_is_not_success(monkeypatch):
    unexpected = FakeResponse()
    unexpected.text = '<html><title>Unknown page</title></html>'
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: unexpected)

    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", attempts=1)

    assert result["success"] is False
    assert result["transport_ok"] is True
    assert result["error_code"] == "funpay_response"


def test_proxy_validation_verifies_profile_id_from_funpay_page_data(monkeypatch):
    profile = FakeResponse()
    profile.text = (
        """<body data-app-data='{"userId":123}'>"""
        '<div class="user-link-name">seller</div></body>'
    )
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: profile)

    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", attempts=1, ip_timeout=0)

    assert result["success"] is True
    assert (result["username"], result["funpay_id"]) == ("seller", 123)


def test_proxy_403_is_a_funpay_restriction_not_a_key_error(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: FakeResponse(status_code=403))

    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", attempts=1)

    assert result["success"] is False
    assert result["error_code"] == "funpay_blocked"
    assert "Golden Key" not in describe_validation_error(result)[1]


def test_proxy_auth_rejection_keeps_safe_specific_reason(monkeypatch):
    def proxy_denies_login(*_args, **_kwargs):
        raise requests.exceptions.ProxyError(
            "Tunnel connection failed: 407 for user:password@example.invalid"
        )

    monkeypatch.setattr(requests, "get", proxy_denies_login)
    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", attempts=1)

    assert result["success"] is False
    assert result["error_code"] == "proxy_auth"
    assert "логин или пароль" in describe_validation_error(result)[1]
    assert "password" not in result["error"]


def test_explicit_https_proxy_is_used_as_https(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        if "funpay.com" in url:
            calls.append(kwargs["proxies"]["https"])
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)
    address = "https://user:pass@host:8000"

    result = try_connect_with_proxy("synthetic", address, attempts=1)

    assert result["success"] is True
    assert result["protocol"] == "https"
    assert result["working_proxy"] == address
    assert calls == [address]


def test_proxy_validation_does_not_forward_key_to_another_site(monkeypatch):
    calls = []
    redirect = FakeResponse(status_code=302)
    redirect.headers = {"Location": "https://outside.example/"}

    def fake_get(url, **kwargs):
        assert kwargs.get("allow_redirects") is False
        calls.append(url)
        return redirect

    monkeypatch.setattr(requests, "get", fake_get)
    result = try_connect_with_proxy("synthetic", "http://user:pass@host:8000", attempts=1)

    assert result["success"] is False
    assert calls and set(calls) == {"https://funpay.com/"}


def test_proxy_validation_stops_attempts_when_time_budget_is_spent(monkeypatch):
    now = 100.0
    timeouts = []

    def fake_get(_url, **kwargs):
        nonlocal now
        timeouts.append(kwargs["timeout"].total)
        now += 5
        raise requests.exceptions.ReadTimeout("temporary timeout")

    monkeypatch.setattr(
        funpay_account, "time", SimpleNamespace(monotonic=lambda: now, sleep=lambda _seconds: None),
    )
    monkeypatch.setattr(requests, "get", fake_get)

    result = try_connect_with_proxy("synthetic", "host:8000:user:pass", timeout=5, attempts=3)

    assert result["success"] is False
    assert result["error_code"] == "proxy_timeout"
    assert timeouts == [5]


@pytest.mark.asyncio
async def test_add_account_requires_proxy():
    with pytest.raises(ValueError, match="Прокси обязателен"):
        await AccountService.add_account(
            telegram_id=1,
            golden_key="golden",
            username="seller",
            funpay_user_id=123,
            proxy_string=None,
        )


def test_funpay_request_without_proxy_is_blocked(monkeypatch):
    account = Account("golden", proxy=None)

    def fail_request(*args, **kwargs):
        raise AssertionError("FunPay request escaped without proxy")

    monkeypatch.setattr(account._session, "request", fail_request)

    with pytest.raises(ProxyError, match="Прокси обязателен"):
        account.method("get", "https://funpay.com/")


def test_funpay_cookie_header_includes_extra_session_cookies():
    proxy = {"http": "http://user:pass@127.0.0.1:8080", "https": "http://user:pass@127.0.0.1:8080"}
    account = Account("golden", proxy=proxy)
    account.phpsessid = "session"
    account._session.cookies.set("golden_seal", "seal", domain="funpay.com")

    cookies = account._build_cookies()

    assert "golden_key=golden" in cookies
    assert "PHPSESSID=session" in cookies
    assert "golden_seal=seal" in cookies


def test_funpay_session_does_not_repeat_read_timeouts_or_post_requests():
    account = Account("golden", proxy={"https": "http://proxy"})
    retries = account._session.get_adapter("https://").max_retries

    assert account.requests_timeout == 30
    assert retries.read == 0
    assert retries.connect == 0
    assert retries.total == 0
    assert retries.allowed_methods == frozenset({"GET"})
