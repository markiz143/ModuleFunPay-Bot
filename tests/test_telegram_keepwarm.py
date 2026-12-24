import asyncio

import pytest
from aiogram.client.session.aiohttp import AiohttpSession

from telegram import connection_keepwarm as keepwarm


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [None, "socks5://127.0.0.1:1080"])
async def test_idle_connections_survive_longer_than_aiohttp_default(proxy, monkeypatch):
    monkeypatch.delenv("TELEGRAM_KEEPALIVE_SEC", raising=False)
    session = AiohttpSession(proxy=proxy) if proxy else AiohttpSession()

    assert keepwarm.configure_session_keepalive(session) is True
    client = await session.create_session()
    try:
        assert client.connector._keepalive_timeout == 120.0
    finally:
        await session.close()


def test_keepalive_setting_is_clamped(monkeypatch):
    monkeypatch.setenv("TELEGRAM_KEEPALIVE_SEC", "5")
    assert keepwarm.keepalive_seconds() == 15.0
    monkeypatch.setenv("TELEGRAM_KEEPALIVE_SEC", "oops")
    assert keepwarm.keepalive_seconds() == 120.0


class _Bot:
    def __init__(self, fail_first: int = 0):
        self.calls = 0
        self.fail_first = fail_first

    async def get_me(self):
        self.calls += 1
        if self.calls <= self.fail_first:
            raise ConnectionError("proxy hiccup")
        return object()


@pytest.mark.asyncio
async def test_keepwarm_pings_parallel_connections_and_survives_errors(monkeypatch):
    monkeypatch.setenv("TELEGRAM_KEEPWARM_SEC", "0.01")
    monkeypatch.setenv("TELEGRAM_KEEPWARM_CONNECTIONS", "2")
    monkeypatch.setattr(keepwarm, "_env_float", _unclamped(keepwarm._env_float))
    bot = _Bot(fail_first=2)

    task = asyncio.create_task(keepwarm.keep_telegram_connections_warm(bot))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if bot.calls >= 6:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert bot.calls >= 6


@pytest.mark.asyncio
async def test_keepwarm_can_be_disabled(monkeypatch):
    monkeypatch.setenv("TELEGRAM_KEEPWARM_SEC", "0")
    bot = _Bot()
    await asyncio.wait_for(keepwarm.keep_telegram_connections_warm(bot), timeout=1)
    assert bot.calls == 0


def _unclamped(original):
    def env_float(name, default, minimum, maximum):
        if name == "TELEGRAM_KEEPWARM_SEC":
            return original(name, default, 0.0, maximum)
        return original(name, default, minimum, maximum)

    return env_float
