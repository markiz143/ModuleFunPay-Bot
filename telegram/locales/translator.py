from __future__ import annotations

import contextlib
import contextvars
import importlib
import logging
import re
from functools import lru_cache
from typing import Any, Generator

from plugin_platform import registry

logger = logging.getLogger("telegram.locales.translator")

CYRILLIC = re.compile("[А-Яа-яЁёІіЇїЄєҐґ]")
_PLACEHOLDER = re.compile(r"\{\{|\}\}|\{(\d+)\}")
_TAG = re.compile(r"(<[^<>]+>)")
_EDGE_LEAD = re.compile(r"^[^\wА-Яа-яЁёІіЇїЄєҐґ<\"'«(]+")
_BOLD_TITLE = re.compile(r"([^\w<]*)<b>([^<>]+)</b>")
_EDGE_TRAIL = re.compile(r"[\s:.,!?…;]+$")
_MAX_DEPTH = 4
_SEPARATORS = re.compile(r"( · | — | – | \| | • | → |; |, )")
_DATE_AT = re.compile(r"(\d{1,2}\.\d{1,2}(?:\.\d{2,4})?,?) в (\d{1,2}:\d{2}(?::\d{2})?)")
_LABEL_ENDINGS = (":", "<code>", ":</b>", ":</b> ", "</b>")
_AT_WORD = {"en": "at", "uk": "о"}
_PARENTHESIS = re.compile(r"(.*\S) \(([^()]+)\)")

_CATALOG_MODULES = {"en": "telegram.locales.catalog_en", "uk": "telegram.locales.catalog_uk"}

_current_user: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "i18n_current_user", default=None
)
_disabled: contextvars.ContextVar[bool] = contextvars.ContextVar("i18n_disabled", default=False)


def set_current_user(user_id: int | None) -> contextvars.Token:
    return _current_user.set(user_id)


def reset_current_user(token: contextvars.Token) -> None:
    _current_user.reset(token)


def current_user_id() -> int | None:
    return _current_user.get()


@contextlib.contextmanager
def no_translate() -> Generator[None, None, None]:
    token = _disabled.set(True)
    try:
        yield
    finally:
        _disabled.reset(token)


def _unescape(text: str) -> str:
    return text.replace("{{", "{").replace("}}", "}")


def _split_template(key: str) -> list[str | int]:
    parts: list[str | int] = []
    buf = ""
    pos = 0
    for match in _PLACEHOLDER.finditer(key):
        buf += key[pos:match.start()]
        if match.group(1) is None:
            buf += match.group(0)[0]
        else:
            if buf:
                parts.append(buf)
            buf = ""
            parts.append(int(match.group(1)))
        pos = match.end()
    buf += key[pos:]
    if buf:
        parts.append(buf)
    return parts


class _Template:
    __slots__ = ("regex", "parts", "order", "weight")

    def __init__(self, key: str, translation: str) -> None:
        source = _split_template(key)
        pattern = []
        self.order: list[int] = []
        for part in source:
            if isinstance(part, int):
                pattern.append("(.*?)")
                self.order.append(part)
            else:
                pattern.append(re.escape(part))
        self.regex = re.compile("".join(pattern), re.S)
        self.parts = _split_template(translation)
        self.weight = sum(len(p) for p in source if isinstance(p, str))

    def render(self, values: dict[int, str]) -> str:
        return "".join(values.get(p, "") if isinstance(p, int) else p for p in self.parts)


class Catalog:
    def __init__(self, mapping: dict[str, str], at_word: str = "at") -> None:
        self.at_word = at_word
        self.exact: dict[str, str] = {}
        self.by_prefix: dict[str, list[_Template]] = {}
        self.by_suffix: dict[str, list[_Template]] = {}
        self.generic: list[_Template] = []
        self.labels: dict[str, list[tuple[str, str]]] = {}
        self._cache: dict[str, str] = {}
        items = list(mapping.items())
        for key, value in list(items):
            if key[:2] in ("· ", "• ") and value[:2] == key[:2] and key[2:] not in mapping:
                items.append((key[2:], value[2:]))
        for key, value in items:
            if not value:
                continue
            if not any(m.group(1) is not None for m in _PLACEHOLDER.finditer(key)):
                plain = _unescape(key)
                self.exact[plain] = _unescape(value)
                stripped = plain.rstrip()
                if stripped.endswith(_LABEL_ENDINGS) and len(stripped) >= 3:
                    self.labels.setdefault(stripped[:2], []).append((plain, _unescape(value)))
                continue
            template = _Template(key, value)
            first, last = _split_template(key)[0], _split_template(key)[-1]
            if isinstance(first, str) and len(first) >= 2:
                self.by_prefix.setdefault(first[:2], []).append(template)
            elif isinstance(last, str) and len(last) >= 2:
                self.by_suffix.setdefault(last[-2:], []).append(template)
            else:
                self.generic.append(template)
        for bucket in (*self.by_prefix.values(), *self.by_suffix.values(), self.generic):
            bucket.sort(key=lambda t: -t.weight)
        for bucket in self.labels.values():
            bucket.sort(key=lambda item: -len(item[0]))

    def line(self, line: str, depth: int = 0) -> str:
        if not line or CYRILLIC.search(line) is None:
            return line
        core = line.strip()
        lead = line[: len(line) - len(line.lstrip())]
        trail = line[len(line.rstrip()):]
        found = self._phrase(core, depth)
        return line if found is None else lead + found + trail

    def _phrase(self, text: str, depth: int) -> str | None:
        hit = self.exact.get(text)
        if hit is not None:
            return hit
        title = _BOLD_TITLE.fullmatch(text)
        if title is not None and title.group(2) in self.exact:  # a known title wins over "{0} {1}"
            return title.group(1) + "<b>" + self.exact[title.group(2)] + "</b>"
        hit = self._template(text, depth)
        if hit is not None:
            return hit
        if depth >= _MAX_DEPTH:
            return None
        for step in (self._edges, self._parenthesis, self._segments, self._tags, self._label, self._key_value):
            hit = step(text, depth)
            if hit is not None:
                return hit
        return self._date_at(text)

    def _parenthesis(self, text: str, depth: int) -> str | None:
        match = _PARENTHESIS.fullmatch(text)
        if match is None:
            return None
        before, inner = match.group(1), match.group(2)
        new_before, new_inner = self.line(before, depth + 1), self.line(inner, depth + 1)
        if new_before == before and new_inner == inner:
            return None
        return f"{new_before} ({new_inner})"

    def _key_value(self, text: str, depth: int) -> str | None:
        if ": " not in text:
            return None
        key, value = text.split(": ", 1)
        translated_key = self.exact.get(key) if CYRILLIC.search(key) else key
        if translated_key is None:
            translated_key = self._edges(key, depth + 1)
        if translated_key is None:
            return None
        return translated_key + ": " + self.line(value, depth + 1)

    def _segments(self, text: str, depth: int) -> str | None:
        pieces = _SEPARATORS.split(text)
        if len(pieces) < 3:
            return None
        changed = False
        out = []
        for index, piece in enumerate(pieces):
            if index % 2 or CYRILLIC.search(piece) is None:
                out.append(piece)
                continue
            translated = self.line(piece, depth + 1)
            changed = changed or translated != piece
            out.append(translated)
        return "".join(out) if changed else None

    def _date_at(self, text: str) -> str | None:
        if _DATE_AT.search(text) is None:
            return None
        return _DATE_AT.sub(lambda m: f"{m.group(1)} {self.at_word} {m.group(2)}", text)

    def _template(self, text: str, depth: int) -> str | None:
        if depth >= _MAX_DEPTH:
            return None
        candidates = self.by_prefix.get(text[:2], [])
        candidates = candidates + self.by_suffix.get(text[-2:], []) + self.generic
        if len(candidates) > 1:
            candidates = sorted(candidates, key=lambda t: -t.weight)
        for template in candidates:
            match = template.regex.fullmatch(text)
            if match is None:
                continue
            values = {
                index: self.line(value, depth + 1)
                for index, value in zip(template.order, match.groups())
            }
            return template.render(values)
        return None

    def _edges(self, text: str, depth: int) -> str | None:
        lead_match = _EDGE_LEAD.match(text)
        lead = lead_match.group(0) if lead_match else ""
        trail_match = _EDGE_TRAIL.search(text[len(lead):])
        trail = trail_match.group(0) if trail_match else ""
        core = text[len(lead): len(text) - len(trail)]
        for opening, closing in (("(", ")"), ("«", "»")):
            if core.startswith(opening) and core.endswith(closing) and len(core) > 2:
                inner = self.line(core[1:-1], depth + 1)
                return None if inner == core[1:-1] else lead + opening + inner + closing + trail
        if not core or core == text or CYRILLIC.search(core) is None:
            return None
        if lead and trail:  # "⬇️ Введите сумму." — the catalog keeps the full stop
            whole = self.exact.get(core + trail) or self._template(core + trail, depth + 1)
            if whole is not None:
                return lead + whole
        hit = self.exact.get(core)
        if hit is None:
            hit = self._template(core, depth + 1)
        return None if hit is None else lead + hit + trail

    def _tags(self, text: str, depth: int) -> str | None:
        pieces = _TAG.split(text)
        if len(pieces) < 3:
            return None
        changed = False
        out = []
        for piece in pieces:
            if piece.startswith("<") or CYRILLIC.search(piece) is None:
                out.append(piece)
                continue
            translated = self.line(piece, depth + 1)
            changed = changed or translated != piece
            out.append(translated)
        return "".join(out) if changed else None

    def _label(self, text: str, depth: int) -> str | None:
        for label, translated in self.labels.get(text[:2], ()):
            if text.startswith(label) and len(text) > len(label):
                rest = text[len(label):]
                return translated + self.line(rest, depth + 1)
        return None

    def text(self, text: str) -> str:
        if CYRILLIC.search(text) is None:
            return text
        hit = self.exact.get(text.strip())
        if hit is not None and "\n" in text:
            return hit
        return "\n".join(self._cached_line(part) for part in text.split("\n"))

    def _cached_line(self, line: str) -> str:
        hit = self._cache.get(line)
        if hit is None:
            hit = self.line(line)
            if len(self._cache) > 20000:
                self._cache.clear()
            self._cache[line] = hit
        return hit


@lru_cache(maxsize=None)
def get_catalog(lang: str) -> Catalog | None:
    module_name = _CATALOG_MODULES.get(lang)
    if module_name is None:
        return None
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        logger.warning("translation catalog %s is missing", module_name)
        return None
    entries = dict(getattr(module, "CATALOG", {}))
    for plugin in registry.plugins():
        name = plugin.spec.catalogs.get(lang)
        if not name:
            continue
        try:
            plugin_catalog = importlib.import_module(f"{registry.NAMESPACE}.{plugin.slug}.{name}")
        except ImportError:
            logger.warning("translation catalog of plugin %s is missing", plugin.slug)
            continue
        for source, translated in plugin_catalog.CATALOG.items():
            entries.setdefault(source, translated)
    return Catalog(entries, _AT_WORD.get(lang, "at"))


@lru_cache(maxsize=2048)
def translate(text: str, lang: str) -> str:
    if not text or lang == "ru":
        return text
    catalog = get_catalog(lang)
    if catalog is None:
        return text
    try:
        return catalog.text(text)
    except Exception as error:
        logger.debug("translate failed: %s", type(error).__name__)
        return text


def _translate_markup(markup: Any, lang: str) -> Any:
    from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

    if isinstance(markup, InlineKeyboardMarkup):
        rows_name = "inline_keyboard"
    elif isinstance(markup, ReplyKeyboardMarkup):
        rows_name = "keyboard"
    else:
        return markup
    changed = False
    rows = []
    for row in getattr(markup, rows_name):
        new_row = []
        for button in row:
            label = getattr(button, "text", None)
            if isinstance(label, str) and CYRILLIC.search(label):
                new_label = translate(label, lang)
                if new_label != label:
                    button = button.model_copy(update={"text": new_label})
                    changed = True
            new_row.append(button)
        rows.append(new_row)
    update: dict[str, Any] = {}
    if changed:
        update[rows_name] = rows
    placeholder = getattr(markup, "input_field_placeholder", None)
    if isinstance(placeholder, str) and CYRILLIC.search(placeholder):
        new_placeholder = translate(placeholder, lang)
        if new_placeholder != placeholder:
            update["input_field_placeholder"] = new_placeholder
    return markup.model_copy(update=update) if update else markup


def _translate_media(media: Any, lang: str) -> Any:
    caption = getattr(media, "caption", None)
    if (
        isinstance(caption, str)
        and CYRILLIC.search(caption)
        and not getattr(media, "caption_entities", None)
    ):
        new_caption = translate(caption, lang)
        if new_caption != caption:
            return media.model_copy(update={"caption": new_caption})
    return media


def _target_user(method: Any) -> int | None:
    chat_id = getattr(method, "chat_id", None)
    if isinstance(chat_id, int) and chat_id > 0:
        return chat_id
    return _current_user.get()


def translate_method(method: Any, lang: str) -> None:
    text = getattr(method, "text", None)
    if isinstance(text, str) and CYRILLIC.search(text) and not getattr(method, "entities", None):
        setattr(method, "text", translate(text, lang))
    caption = getattr(method, "caption", None)
    if (
        isinstance(caption, str)
        and CYRILLIC.search(caption)
        and not getattr(method, "caption_entities", None)
    ):
        setattr(method, "caption", translate(caption, lang))
    media = getattr(method, "media", None)
    if isinstance(media, list):
        setattr(method, "media", [_translate_media(item, lang) for item in media])
    elif media is not None and hasattr(media, "caption"):
        setattr(method, "media", _translate_media(media, lang))
    markup = getattr(method, "reply_markup", None)
    if markup is not None:
        setattr(method, "reply_markup", _translate_markup(markup, lang))


def _language_for(user_id: int) -> str:
    from telegram.locales import get_lang

    return get_lang(user_id)


def install(bot: Any) -> None:
    from aiogram.client.session.middlewares.base import BaseRequestMiddleware

    class TranslateRequestMiddleware(BaseRequestMiddleware):
        async def __call__(self, make_request, bot, method):  # type: ignore[override]
            if not _disabled.get():
                try:
                    user_id = _target_user(method)
                    if user_id is not None:
                        lang = _language_for(user_id)
                        if lang != "ru":
                            translate_method(method, lang)
                except Exception as error:
                    logger.debug("translation skipped: %s", type(error).__name__)
            return await make_request(bot, method)

    session = getattr(bot, "session", None)
    if session is not None:
        session.middleware(TranslateRequestMiddleware())


async def current_user_middleware(handler, event, data):
    user = data.get("event_from_user")
    token = _current_user.set(getattr(user, "id", None))
    try:
        return await handler(event, data)
    finally:
        _current_user.reset(token)
