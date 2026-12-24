from __future__ import annotations

import asyncio
import contextvars
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, SendMessage, SendPhoto

from telegram import start_effect

MSK = ZoneInfo("Europe/Moscow")
DEC = datetime(2026, 12, 20, 12, 0, tzinfo=MSK)


@pytest.fixture(autouse=True)
def _fresh_rejected(monkeypatch):
    monkeypatch.setattr(start_effect, "_rejected", set())


class _Session:
    def __init__(self):
        self.middlewares = []

    def middleware(self, mw):
        self.middlewares.append(mw)


class _Bot:
    def __init__(self):
        self.session = _Session()


def _run(coro_factory):
    return contextvars.copy_context().run(lambda: asyncio.run(coro_factory()))


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (datetime(2026, 12, 1, 0, 1, tzinfo=MSK), True),
        (datetime(2027, 1, 14, 23, 0, tzinfo=MSK), True),
        (datetime(2027, 1, 15, 0, 1, tzinfo=MSK), False),
        (datetime(2026, 11, 30, 23, 59, tzinfo=MSK), False),
    ],
)
def test_season_bounds(when, expected):
    assert start_effect.is_season(when) is expected


def test_effect_goes_on_first_reply_only(monkeypatch):
    monkeypatch.delenv("START_EFFECT_ID", raising=False)
    bot = _Bot()
    start_effect.install(bot)
    mw = bot.session.middlewares[0]
    sent = []

    async def make_request(_bot, method):
        sent.append(getattr(method, "message_effect_id", None))
        return True

    async def scenario():
        assert start_effect.arm(42, "private", DEC)
        await mw(make_request, bot, AnswerCallbackQuery(callback_query_id="x"))
        await mw(make_request, bot, SendMessage(chat_id=7, text="other chat"))
        await mw(make_request, bot, SendMessage(chat_id=42, text="welcome"))
        await mw(make_request, bot, SendPhoto(chat_id=42, photo="x"))

    _run(scenario)
    assert sent == [None, None, start_effect.CONFETTI_EFFECT_ID, None]


@pytest.mark.parametrize(
    ("chat_type", "when", "env"),
    [
        ("group", DEC, None),
        ("private", datetime(2026, 6, 1, tzinfo=MSK), None),
        ("private", DEC, ""),
    ],
)
def test_no_effect_outside_private_season_or_when_disabled(monkeypatch, chat_type, when, env):
    if env is None:
        monkeypatch.delenv("START_EFFECT_ID", raising=False)
    else:
        monkeypatch.setenv("START_EFFECT_ID", env)
    assert start_effect.arm(42, chat_type, when) is False
    assert start_effect.take(SendMessage(chat_id=42, text="hi")) is None


def test_rejected_effect_is_resent_without_it(monkeypatch):
    monkeypatch.setenv("START_EFFECT_ID", "123")
    bot = _Bot()
    start_effect.install(bot)
    mw = bot.session.middlewares[0]
    calls = []

    async def make_request(_bot, method):
        calls.append(method.message_effect_id)
        if method.message_effect_id:
            raise TelegramBadRequest(method=method, message="Bad Request: EFFECT_ID_INVALID")
        return "ok"

    async def scenario():
        start_effect.arm(42, "private", DEC)
        return await mw(make_request, bot, SendMessage(chat_id=42, text="welcome"))

    assert _run(scenario) == "ok"
    assert calls == ["123", None]


def test_premium_required_effect_is_dropped_and_not_retried(monkeypatch):
    monkeypatch.setenv("START_EFFECT_ID", "777")
    monkeypatch.setattr(start_effect, "_rejected", set())
    bot = _Bot()
    start_effect.install(bot)
    mw = bot.session.middlewares[0]
    calls = []

    async def make_request(_bot, method):
        calls.append(method.message_effect_id)
        if method.message_effect_id:
            raise TelegramBadRequest(method=method, message="Bad Request: PREMIUM_ACCOUNT_REQUIRED")
        return "ok"

    async def scenario():
        start_effect.arm(42, "private", DEC)
        return await mw(make_request, bot, SendMessage(chat_id=42, text="welcome"))

    assert _run(scenario) == "ok"
    assert _run(scenario) == "ok"
    assert calls == ["777", None, None]


def test_error_without_effect_is_not_swallowed(monkeypatch):
    monkeypatch.delenv("START_EFFECT_ID", raising=False)
    bot = _Bot()
    start_effect.install(bot)
    mw = bot.session.middlewares[0]

    async def make_request(_bot, method):
        raise TelegramBadRequest(method=method, message="Bad Request: chat not found")

    async def scenario():
        start_effect.arm(42, "private", DEC)
        await mw(make_request, bot, SendMessage(chat_id=42, text="welcome"))

    with pytest.raises(TelegramBadRequest):
        _run(scenario)


def test_arm_for_odd_message_never_raises():
    from types import SimpleNamespace

    assert start_effect.arm_for_message(SimpleNamespace(text="/start")) is False
    assert start_effect.take(SendMessage(chat_id=42, text="hi")) is None
