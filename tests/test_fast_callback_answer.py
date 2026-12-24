import asyncio

import pytest
from aiogram.types import CallbackQuery, User

from telegram.middlewares.fast_callback_answer import FastCallbackAnswerMiddleware


def _callback(data):
    callback = CallbackQuery(id="1", from_user=User(id=5, is_bot=False, first_name="u"), chat_instance="c", data=data)
    calls = []

    async def answer(text=None, **kwargs):
        calls.append({"text": text, **kwargs} if text else kwargs)

    object.__setattr__(callback, "answer", answer)
    return callback, calls


@pytest.mark.asyncio
async def test_key_check_answers_with_its_own_popup_not_an_early_empty_ack():
    callback, calls = _callback("set_tka:check:7")

    async def handler(event, data):
        await asyncio.sleep(0)
        await event.answer("✅ Ключ работает. Баланс: $4.82", show_alert=True)

    await FastCallbackAnswerMiddleware()(handler, callback, {})
    await asyncio.sleep(0)
    assert calls == [{"text": "✅ Ключ работает. Баланс: $4.82", "show_alert": True}]


@pytest.mark.asyncio
async def test_other_buttons_keep_the_fast_empty_ack():
    callback, calls = _callback("set_tka:ai:7")

    async def handler(event, data):
        await event.answer()

    await FastCallbackAnswerMiddleware()(handler, callback, {})
    await asyncio.sleep(0)
    assert calls == [{}]


def test_account_added_screen_has_no_hint_and_closing_divider():
    from telegram.handlers.accounts import _ACCOUNT_DIVIDER, _add_account_success_text

    text = _add_account_success_text("seller", "87.***:8000")
    assert "Module уже может работать" not in text
    assert text.count(_ACCOUNT_DIVIDER) == 1
    assert text.rstrip().endswith("</code>")
