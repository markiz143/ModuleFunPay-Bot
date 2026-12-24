from __future__ import annotations

import functools
import logging
import time
from typing import Callable, TypeVar

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.models import User
from database.session import get_session_sync
from plugin_platform import registry
from telegram.instruction_links import INSTRUCTION_LINKS

try:
    from telegram.instruction_links import INSTRUCTION_LINKS_BY_LANG
except ImportError:  # pragma: no cover
    INSTRUCTION_LINKS_BY_LANG = {"ru": INSTRUCTION_LINKS}
from telegram.locales.translator import current_user_id

logger = logging.getLogger("telegram.instructions")

INSTRUCTION_BUTTON_TEXT = "📖 Инструкция"
_CACHE_TTL_SECONDS = 60.0
_MAX_CACHE = 10_000
_cache: dict[int, tuple[float, bool]] = {}

F = TypeVar("F", bound=Callable[..., InlineKeyboardMarkup])


def instruction_url(key: str, user_id: int | None = None) -> str | None:
    user_id = current_user_id() if user_id is None else user_id
    lang = "ru"
    if user_id is not None:
        try:
            from telegram.locales import get_lang

            lang = get_lang(user_id) or "ru"
        except Exception:
            lang = "ru"
    plugin = registry.get(key)
    if plugin is not None:
        return plugin.spec.instructions.get(lang) or plugin.spec.instructions.get("ru")
    return (INSTRUCTION_LINKS_BY_LANG.get(lang) or {}).get(key) or INSTRUCTION_LINKS.get(key)


def instructions_enabled(user_id: int) -> bool:
    now = time.monotonic()
    cached = _cache.get(user_id)
    if cached is not None and cached[0] > now:
        return cached[1]
    try:
        with get_session_sync() as session:
            value = session.query(User.show_instructions).filter(User.id == user_id).scalar()
    except Exception as error:
        logger.warning("Instruction setting lookup failed: %s", type(error).__name__)
        return True
    enabled = True if value is None else bool(value)
    if len(_cache) > _MAX_CACHE:
        _cache.clear()
    _cache[user_id] = (now + _CACHE_TTL_SECONDS, enabled)
    return enabled


def set_instructions_enabled(user_id: int, enabled: bool) -> None:
    with get_session_sync() as session:
        user = session.get(User, user_id)
        if user is not None:
            user.show_instructions = bool(enabled)
    _cache[user_id] = (time.monotonic() + _CACHE_TTL_SECONDS, bool(enabled))


def instruction_button(key: str, user_id: int | None = None) -> InlineKeyboardButton | None:
    user_id = current_user_id() if user_id is None else user_id
    url = instruction_url(key, user_id)
    if not url or user_id is None or not instructions_enabled(user_id):
        return None
    return InlineKeyboardButton(text=INSTRUCTION_BUTTON_TEXT, url=url)


def add_instruction_row(
    markup: InlineKeyboardMarkup, key: str, user_id: int | None = None
) -> InlineKeyboardMarkup:
    button = instruction_button(key, user_id)
    if button is None or not isinstance(markup, InlineKeyboardMarkup):
        return markup
    rows = [list(row) for row in markup.inline_keyboard]
    if any(b.url == button.url for row in rows for b in row):
        return markup
    position = len(rows) - 1 if len(rows) > 1 else len(rows)
    rows.insert(position, [button])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def with_instruction(key: str) -> Callable[[F], F]:
    def decorate(builder: F) -> F:
        @functools.wraps(builder)
        def wrapper(*args, **kwargs):
            return add_instruction_row(builder(*args, **kwargs), key)

        wrapper.instruction_key = key  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorate
