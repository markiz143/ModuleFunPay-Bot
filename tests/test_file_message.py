import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest

from telegram.file_message import FILE_DELETE_CALLBACK, delete_file_message, file_delete_markup

ROOT = Path(__file__).resolve().parents[1]


def test_markup_is_single_red_cancel():
    rows = file_delete_markup().inline_keyboard
    assert len(rows) == 1 and len(rows[0]) == 1
    button = rows[0][0]
    assert "Отмена" in button.text
    assert button.style == "danger"
    assert button.callback_data == FILE_DELETE_CALLBACK


@pytest.mark.asyncio
async def test_cancel_deletes_file_message():
    callback = MagicMock()
    callback.message.delete = AsyncMock()
    callback.answer = AsyncMock()
    await delete_file_message(callback)
    callback.message.delete.assert_awaited_once()
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_on_old_message_does_not_crash():
    callback = MagicMock()
    callback.message.delete = AsyncMock(
        side_effect=TelegramBadRequest(method=MagicMock(), message="message can't be deleted")
    )
    callback.answer = AsyncMock()
    await delete_file_message(callback)
    callback.answer.assert_awaited_once()


def test_every_sent_file_has_a_cancel_button():
    missing = []
    for path in (ROOT / "telegram").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"\.(send_document|answer_document)\(", text):
            depth, i = 1, match.end()
            while depth and i < len(text):
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            if "reply_markup=" not in text[match.end():i]:
                line = text.count("\n", 0, match.start()) + 1
                missing.append(f"{path.relative_to(ROOT)}:{line}")
    assert missing == []


def test_router_is_registered():
    source = (ROOT / "telegram" / "bot.py").read_text(encoding="utf-8")
    assert "file_message_router" in source.split("dp.include_routers(", 1)[1].split(")", 1)[0]
