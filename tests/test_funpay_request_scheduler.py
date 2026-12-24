from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import format_datetime
import threading
import time
from unittest.mock import Mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from funpay_api.account import Account
from funpay_api.exceptions import RequestError
from funpay_api import request_scheduler as rs


def test_proxy_budget_shared_without_credentials():
    first = rs.request_keys("key1", {"https": "socks5://alice:secret@host:1080"})
    second = rs.request_keys("key2", {"https": "socks5h://bob:other@host:1080"})
    assert len(set(first) & set(second)) == 1
    assert "secret" not in str(first)
    assert first == rs.request_keys("key1", {"https": "socks5://alice:new@host:1080"})


@pytest.mark.parametrize("value, expected", [("12", 12), ("0", 0), ("nan", None), ("invalid", None)])
def test_retry_after(value, expected):
    assert rs.retry_after_seconds(value) == expected


def test_retry_after_http_date():
    assert rs.retry_after_seconds(format_datetime(datetime.fromtimestamp(120, timezone.utc)), wall_time=100) == 20


def test_cooldown_shared_with_proxy_and_survives_concurrent_success(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(rs.time, "monotonic", lambda: clock[0])
    scheduler = rs.RequestScheduler()
    scheduler.observe(("a", "proxy"), 429, "42")
    scheduler.observe(("b", "proxy"), 200)
    assert scheduler.snapshot(("b", "proxy"))["cooldown_seconds"] == 42
    clock[0] = 143
    scheduler.observe(("a", "proxy"), 429)
    assert scheduler.snapshot(("a",))["cooldown_seconds"] == 30


def test_gateway_backoff_and_conflict_no_replay():
    scheduler = rs.RequestScheduler()
    scheduler.observe(("a",), 502)
    assert 1 < scheduler.snapshot(("a",))["cooldown_seconds"] <= 2
    scheduler.observe(("b",), 409)
    assert scheduler.snapshot(("b",))["cooldown_seconds"] == 0


def test_buyer_can_use_reserved_slot_while_background_is_running():
    scheduler = rs.RequestScheduler(interval=0, background_interval=0)
    entered = threading.Event()
    with scheduler.slot(("a",), background=True):
        def buyer():
            with scheduler.slot(("a",)):
                entered.set()
        thread = threading.Thread(target=buyer)
        thread.start()
        assert entered.wait(1)
        thread.join(1)
    assert scheduler.snapshot(("a",))["active"] == 0


def test_queued_buyer_precedes_background():
    scheduler = rs.RequestScheduler(interval=0, background_interval=0, concurrency=1)
    order = []

    def request(name, background):
        with scheduler.slot(("a",), background=background):
            order.append(name)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with scheduler.slot(("a",)):
            bg = pool.submit(request, "background", True)
            fg = pool.submit(request, "buyer", False)
            deadline = time.monotonic() + 1
            while not scheduler.snapshot(("a",))["foreground_waiting"]:
                assert time.monotonic() < deadline
                time.sleep(0.001)
        fg.result(timeout=2)
        bg.result(timeout=2)
    assert order == ["buyer", "background"]


def test_background_pacing_and_cancellation():
    scheduler = rs.RequestScheduler(interval=0, background_interval=0.12)
    with scheduler.slot(("a",), background=True):
        pass
    with scheduler.slot(("a",), background=True) as waited:
        assert waited >= 0.1
    scheduler.observe(("a",), 429, "300")
    stop = threading.Event()
    stop.set()
    with pytest.raises(RequestError, match="before sending"):
        with scheduler.slot(("a",), background=True, stop_event=stop):
            pytest.fail("cancelled request admitted")
    assert scheduler.snapshot(("a",))["active"] == 0


@pytest.mark.parametrize("status", [429, 502, 409])
def test_account_does_not_replay_http_errors(monkeypatch, status):
    scheduler = rs.RequestScheduler(interval=0, background_interval=0)
    monkeypatch.setattr(rs, "scheduler", scheduler)
    account = Account("key", proxy={"https": "http://host:80"})
    response = requests.Response()
    response.status_code = status
    response.url = "https://funpay.com/lots/offerSave"
    response._content = b"error"
    response.headers["Retry-After"] = "9"
    account._session.request = Mock(return_value=response)
    with pytest.raises(RequestError):
        account.method("post", "lots/offerSave", payload={"price": 10}, raise_not_200=True)
    account._session.request.assert_called_once()
    assert account._session.request.call_args.kwargs["allow_redirects"] is False
    assert account._session.adapters["https://"].max_retries.total == 0
    if status == 429:
        assert scheduler.snapshot(rs.request_keys(account.golden_key, account.proxy))["cooldown_seconds"] > 8


@pytest.mark.parametrize("error, wait", [(False, 2731), (True, 17), (True, 0)])
def test_raise_uses_exact_server_wait(error, wait):
    account = Account("key")
    account._initiated = True
    account.method = Mock(return_value=Mock(json=lambda: {"error": error, "wait": wait, "msg": "Wait an hour."}))
    result = account.raise_lots(1, [2])
    assert result["wait_time"] == wait


def test_duplicate_price_work_shares_one_inflight_operation():
    entered, release = threading.Event(), threading.Event()
    calls = []

    @rs.coalesce_price_updates
    def edit(account, lot_id, price, node_id, **kwargs):
        calls.append(price)
        entered.set()
        assert release.wait(2)
        return True
    account = Mock(golden_key="key")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(edit, account, 1, 10)
        assert entered.wait(1)
        second = pool.submit(edit, account, 1, 10)
        time.sleep(0.05)
        release.set()
        assert first.result(timeout=2) and second.result(timeout=2)
    assert calls == [10]
    assert edit(account, 1, 10)
    assert calls == [10, 10]


def test_unchanged_live_price_skips_save():
    account = Account("key")
    account._initiated = True
    account.method = Mock(return_value=Mock(content=b'<form class="form-offer-editor"><input name="price" value="10.00"></form>'))
    assert account.update_lot_price(1, 10)
    account.method.assert_called_once()


@pytest.mark.asyncio
async def test_runtime_preserves_priority_for_every_request_in_job(monkeypatch):
    from services import async_runtime, vacation_control
    from unittest.mock import AsyncMock
    monkeypatch.setattr(vacation_control, "wait_for_vacation_resume", AsyncMock(return_value=True))
    monkeypatch.setattr(async_runtime.runtime, "is_running", lambda: False)
    monkeypatch.setattr(rs, "scheduler", rs.RequestScheduler(interval=0, background_interval=0))
    account = Account("scope-test", proxy={"https": "http://unused:80"})
    priorities = []
    response = requests.Response()
    response.status_code, response.url = 200, "https://funpay.com/"

    def send(**kwargs):
        priorities.append(rs._local.scope[0])
        return response
    account._session.request = send

    def job():
        account.method("get", "test")
        account.method("get", "test")
    await async_runtime.run_background(1, job)
    await async_runtime.run_foreground(1, job, operation="funpay-poll")
    assert priorities == [True, True, False, False]


def test_failed_transport_releases_budget(monkeypatch):
    scheduler = rs.RequestScheduler(interval=0)
    monkeypatch.setattr(rs, "scheduler", scheduler)
    account = Account("transport-test", proxy={"https": "http://unused:80"})
    account._session.request = Mock(side_effect=requests.exceptions.Timeout("timeout"))
    with pytest.raises(RequestError):
        account.method("post", "runner/")
    assert scheduler.snapshot(rs.request_keys(account.golden_key, account.proxy))["active"] == 0
    account._session.request.assert_called_once()


@pytest.mark.parametrize("method", ["get", "post"])
def test_real_http_adapter_returns_429_once(monkeypatch, method):
    scheduler = rs.RequestScheduler(interval=0)
    monkeypatch.setattr(rs, "scheduler", scheduler)
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.command)
            self.send_response(429)
            self.send_header("Retry-After", "60")
            self.end_headers()
        do_POST = do_GET

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        account = Account("test", proxy={"https": "http://unused:80"}, requests_timeout=2)
        account._session.trust_env = False
        account.BASE_URL = f"http://127.0.0.1:{server.server_port}"
        response = account.method(method, "test")
        assert response.status_code == 429
        assert calls == [method.upper()]
        assert scheduler.snapshot(rs.request_keys(account.golden_key, account.proxy))["cooldown_seconds"] > 59
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cancellation_has_its_own_type_but_stays_a_request_error():
    from funpay_api.exceptions import RequestCancelled

    scheduler = rs.RequestScheduler(interval=0)
    stop = threading.Event()
    stop.set()
    with pytest.raises(RequestCancelled) as caught:
        with scheduler.slot(("a",), stop_event=stop):
            pytest.fail("cancelled request admitted")
    assert isinstance(caught.value, RequestError)
