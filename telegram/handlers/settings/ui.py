from __future__ import annotations

import html
import re

from aiogram.types import CallbackQuery, Message

from telegram.keyboards.ui import section_separator
from telegram.utils import LOADING_EMOJI


_TAG_RE = re.compile(r"<[^>]+>")
_DIVIDER_RE = re.compile(r"^[━─—_\-]{5,}$")
_INPUT_PROMPT_RE = re.compile(r"^(Введите|Отправьте|Укажите)\b", re.IGNORECASE)


def _plain_heading(value: str) -> str:
    return html.unescape(_TAG_RE.sub("", value)).strip()


def settings_screen(
    title: str,
    body: str | None = None,
    *,
    force_separator: bool = False,
) -> str:
    clean_title = str(title or "").strip()
    clean_body = str(body or "").strip()
    if not clean_body:
        if force_separator:
            return (
                f"{clean_title}\n"
                f"{section_separator(_plain_heading(clean_title))}"
            )
        return clean_title
    return (
        f"{clean_title}\n"
        f"{section_separator(_plain_heading(clean_title))}\n"
        f"{clean_body}"
    )


def settings_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    text = value.replace("\r\n", "\n").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = text.splitlines()
    if len(lines) < 2:
        return text

    first = lines[0].strip()
    remaining = lines[1:]
    while remaining and not remaining[0].strip():
        remaining.pop(0)
    if not remaining or _DIVIDER_RE.fullmatch(remaining[0].strip()):
        return text
    if "<b>" not in first and first[:1].isalnum():
        return text
    body = "\n".join(remaining)
    if not any(line.lstrip().startswith("⬇️") for line in remaining):
        decorated = remaining.copy()
        for index, line in enumerate(decorated):
            plain = _plain_heading(line)
            if _INPUT_PROMPT_RE.match(plain):
                decorated[index] = f"⬇️ {line.lstrip()}"
                break
        body = "\n".join(decorated)
    return settings_screen(first, body)


def settings_error(title: str, detail: str | None = None) -> str:
    body = detail or "Попробуйте снова через несколько секунд."
    clean_title = title.lstrip("❌").strip()
    return settings_screen(f"❌ <b>{clean_title}</b>", body)


async def show_settings_loading(callback: CallbackQuery) -> None:
    try:
        await callback.message.edit_text(
            LOADING_EMOJI,
            reply_markup=None,
            parse_mode="HTML",
        )
    except Exception as error:
        if "message is not modified" not in str(error).lower():
            raise


async def show_settings_message_loading(
    message: Message,
    *,
    bot,
    prompt_message_id: int | None = None,
) -> tuple[int, int]:
    if prompt_message_id:
        try:
            await bot.edit_message_text(
                LOADING_EMOJI,
                chat_id=message.chat.id,
                message_id=prompt_message_id,
                reply_markup=None,
                parse_mode="HTML",
            )
            return message.chat.id, prompt_message_id
        except Exception as error:
            if "message is not modified" not in str(error).lower():
                raise

    loading_message = await bot.send_message(
        message.chat.id,
        LOADING_EMOJI,
        parse_mode="HTML",
    )
    return loading_message.chat.id, loading_message.message_id
