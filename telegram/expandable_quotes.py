from __future__ import annotations

import html
import logging
import re
from typing import Any

logger = logging.getLogger("telegram.expandable_quotes")

MAX_LINES = 4
MAX_CHARS = 250
_QUOTE_RE = re.compile(r"<blockquote>(.*?)</blockquote>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _is_long(inner: str) -> bool:
    visible = html.unescape(_TAG_RE.sub("", inner)).strip()
    return len(visible) > MAX_CHARS or visible.count("\n") + 1 > MAX_LINES


def make_long_quotes_expandable(text: str) -> str:
    if not text or "<blockquote>" not in text:
        return text
    return _QUOTE_RE.sub(
        lambda m: f"<blockquote expandable>{m.group(1)}</blockquote>" if _is_long(m.group(1)) else m.group(0),
        text,
    )


_DIVIDER_GAP_RE = re.compile(r"((?:━|─){6,}(?:</[a-z]+>)*)[ \t]*\n(?:[ \t]*\n)+")


def tighten_dividers(text: str) -> str:
    if not text or ("━" not in text and "─" not in text):
        return text
    return _DIVIDER_GAP_RE.sub(lambda m: m.group(1) + "\n", text)


def _is_html(method: Any, field: str, bot: Any) -> bool:
    from aiogram.client.default import Default

    if getattr(method, field, None):
        return False
    mode = getattr(method, "parse_mode", None)
    if isinstance(mode, Default):
        mode = getattr(getattr(bot, "default", None), "parse_mode", None)
    return str(getattr(mode, "value", mode) or "").upper() == "HTML"


def apply(method: Any, bot: Any) -> None:
    text = getattr(method, "text", None)
    if isinstance(text, str) and _is_html(method, "entities", bot):
        setattr(method, "text", make_long_quotes_expandable(tighten_dividers(text)))
    caption = getattr(method, "caption", None)
    if isinstance(caption, str) and _is_html(method, "caption_entities", bot):
        setattr(method, "caption", make_long_quotes_expandable(tighten_dividers(caption)))


def install(bot: Any) -> None:
    from aiogram.client.session.middlewares.base import BaseRequestMiddleware

    class ExpandableQuoteMiddleware(BaseRequestMiddleware):
        async def __call__(self, make_request, bot, method):  # type: ignore[override]
            try:
                apply(method, bot)
            except Exception as error:
                logger.debug("expandable quotes skipped: %s", type(error).__name__)
            return await make_request(bot, method)

    session = getattr(bot, "session", None)
    if session is not None:
        session.middleware(ExpandableQuoteMiddleware())
