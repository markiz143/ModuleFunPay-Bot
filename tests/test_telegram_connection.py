from types import SimpleNamespace

import pytest

from bot.config import config
from bot.main import prepare_telegram
import telegram.bot as bot_module


class _FakeBot:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeSession:
    def __init__(self, proxy):
        self.proxy = proxy


def test_create_bot_without_proxy(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_PROXY_URL", "")
    monkeypatch.setattr(bot_module, "Bot", _FakeBot)

    bot = bot_module.create_bot()

    assert "session" not in bot.kwargs


def test_create_bot_with_dedicated_telegram_proxy(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_PROXY_URL", "socks5://127.0.0.1:40000")
    monkeypatch.setattr(bot_module, "Bot", _FakeBot)
    monkeypatch.setattr("telegram.telegram_session.make_telegram_session", _FakeSession)

    bot = bot_module.create_bot()

    assert bot.kwargs["session"].proxy == "socks5://127.0.0.1:40000"


@pytest.mark.asyncio
async def test_prepare_telegram_checks_identity_and_discards_stale_updates():
    calls = []
    identity = SimpleNamespace(username="module_funpay_bot")

    class Bot:
        async def get_me(self):
            calls.append("get_me")
            return identity

        async def delete_webhook(self, *, drop_pending_updates):
            calls.append(("delete_webhook", drop_pending_updates))

    result = await prepare_telegram(Bot())

    assert result is identity
    assert calls == ["get_me", ("delete_webhook", True)]


@pytest.mark.asyncio
async def test_prepare_telegram_retries_transient_network_error(monkeypatch):
    calls = []
    identity = SimpleNamespace(username="module_funpay_bot")

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("bot.main.asyncio.sleep", no_wait)

    class Bot:
        async def get_me(self):
            calls.append("get_me")
            if calls.count("get_me") == 1:
                raise TimeoutError
            return identity

        async def delete_webhook(self, *, drop_pending_updates):
            calls.append(("delete_webhook", drop_pending_updates))

    result = await prepare_telegram(Bot(), attempts=2)

    assert result is identity
    assert calls == [
        "get_me",
        "get_me",
        ("delete_webhook", True),
    ]
