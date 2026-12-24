import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiogram.exceptions import TelegramNetworkError

from telegram import telegram_session as ts


def _network_error(cause: BaseException) -> TelegramNetworkError:
    error = TelegramNetworkError(method=SimpleNamespace(), message="x")
    error.__cause__ = cause
    return error


def _connect_refused():
    return aiohttp.ClientConnectorError(SimpleNamespace(ssl=None, host="api.telegram.org", port=443), OSError("refused"))


@pytest.fixture
def session(monkeypatch):
    s = ts.DirectFirstSession("http://proxy.example:1", ips=("149.154.167.220",), connect_timeout=3)
    s.fallback.make_request = AsyncMock(return_value="via-proxy")
    return s


@pytest.mark.asyncio
async def test_direct_answer_is_used(session):
    session._direct_request = AsyncMock(return_value="direct")
    assert await session.make_request(None, None) == "direct"
    session.fallback.make_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_connection_goes_through_proxy_and_rests_direct(session):
    session._direct_request = AsyncMock(side_effect=_network_error(_connect_refused()))
    assert await session.make_request(None, None) == "via-proxy"
    assert session.direct_available() is False
    session._direct_request.reset_mock()
    assert await session.make_request(None, None) == "via-proxy"
    session._direct_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_connect_timeout_also_falls_back(session):
    session._direct_request = AsyncMock(side_effect=_network_error(aiohttp.ConnectionTimeoutError()))
    assert await session.make_request(None, None) == "via-proxy"


@pytest.mark.asyncio
async def test_sent_but_unanswered_request_is_not_repeated(session):
    session._direct_request = AsyncMock(side_effect=_network_error(asyncio.TimeoutError()))
    with pytest.raises(TelegramNetworkError):
        await session.make_request(None, None)
    session.fallback.make_request.assert_not_awaited()
    assert session.direct_available() is True


@pytest.mark.asyncio
async def test_resolver_pins_only_telegram():
    resolver = ts.PinnedTelegramResolver(("149.154.167.220",))
    pinned = await resolver.resolve("api.telegram.org", 443, socket.AF_INET)
    assert [item["host"] for item in pinned] == ["149.154.167.220"]
    await resolver.close()


def test_without_proxy_aiogram_default_is_kept(monkeypatch):
    assert ts.make_telegram_session(None) is None
    monkeypatch.setenv("TELEGRAM_DIRECT", "0")
    plain = ts.make_telegram_session("http://proxy.example:1")
    assert not isinstance(plain, ts.DirectFirstSession)
