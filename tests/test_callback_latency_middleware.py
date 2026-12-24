from pathlib import Path
from types import SimpleNamespace

import pytest

from telegram.middlewares.fast_callback_answer import FastCallbackAnswerMiddleware


def test_callback_ack_is_outer_and_follows_the_access_check():
    source = (Path(__file__).parents[1] / "telegram" / "bot.py").read_text(
        encoding="utf-8"
    )

    debounce = source.index(
        "dp.callback_query.outer_middleware(DebounceMiddleware())"
    )
    answer = source.index(
        "dp.callback_query.outer_middleware(FastCallbackAnswerMiddleware())"
    )
    owner_only = source.index("dp.callback_query.outer_middleware(owner_only)")

    assert owner_only < debounce < answer
    assert "from aiogram.utils.callback_answer import" not in source
    assert "dp.callback_query.middleware(DebounceMiddleware" not in source


@pytest.mark.asyncio
async def test_fast_callback_answer_does_not_block_menu_handler():
    gate = __import__("asyncio").Event()
    calls = []

    async def original_answer(*args, **kwargs):
        calls.append(("network_answer", args, kwargs))
        await gate.wait()
        return "answered"

    async def handler(event, data):
        calls.append("handler_started")
        assert await event.answer() is None
        calls.append("menu_edited")
        return "done"

    event = SimpleNamespace(answer=original_answer)
    middleware = FastCallbackAnswerMiddleware()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        "telegram.middlewares.fast_callback_answer.CallbackQuery",
        type(event),
    )
    try:
        result = await middleware(handler, event, {})
    finally:
        gate.set()
        await __import__("asyncio").sleep(0)
        monkeypatch.undo()

    assert result == "done"
    assert calls[:2] == ["handler_started", "menu_edited"]


@pytest.mark.asyncio
async def test_fast_callback_answer_accepts_aiogram_method_objects():
    import asyncio

    sent = []

    class AwaitableMethod:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __await__(self):
            async def _send():
                sent.append(self.kwargs)
                return True
            return _send().__await__()

    class FakeCallback:
        def answer(self, **kwargs):
            return AwaitableMethod(**kwargs)

    event = FakeCallback()

    async def handler(evt, data):
        assert await evt.answer() is None
        return "menu"

    import telegram.middlewares.fast_callback_answer as fca
    orig_cls = fca.CallbackQuery
    fca.CallbackQuery = FakeCallback
    try:
        result = await FastCallbackAnswerMiddleware()(handler, event, {})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    finally:
        fca.CallbackQuery = orig_cls
    assert result == "menu"
    assert sent == [{}]
