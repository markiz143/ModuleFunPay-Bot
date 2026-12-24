from __future__ import annotations

import re
import threading

SUPPORT = "support"
ARBITRATION = "arbitration"
MODERATION = "moderation"

_BADGES = {
    "поддержка": SUPPORT, "підтримка": SUPPORT, "support": SUPPORT,
    "арбитраж": ARBITRATION, "арбітраж": ARBITRATION, "arbitration": ARBITRATION,
    "модерация": MODERATION, "модерація": MODERATION, "moderation": MODERATION,
}

LABELS = {SUPPORT: "Поддержка FunPay", ARBITRATION: "Арбитраж FunPay", MODERATION: "Модерация FunPay"}

_staff_ids: dict[int, str] = {}
_lock = threading.Lock()

_RESOLVED_RE = re.compile(
    r"вернул[а-я]*\s+деньги|возврат\s+средств|подтвердил[а-я]*\s+успешное\s+выполнение"
    r"|повернув\s+гроші|підтвердив\s+успішне|refunded|confirmed\s+the\s+successful",
    re.IGNORECASE,
)


def badge_kind(label: str | None) -> str | None:
    return _BADGES.get(str(label or "").strip().casefold())


def is_funpay_chat(chat_name: str | None) -> bool:
    return str(chat_name or "").strip().casefold() == "funpay"


def remember(author_id, kind: str | None) -> None:
    try:
        author = int(author_id)
    except (TypeError, ValueError):
        return
    if kind and author > 0:
        with _lock:
            _staff_ids[author] = kind


def known_kind(author_id) -> str | None:
    try:
        return _staff_ids.get(int(author_id))
    except (TypeError, ValueError):
        return None


def kind_from_html(parser, author_id=None) -> str | None:
    kind = None
    author_div = parser.find("div", {"class": "media-user-name"}) if parser is not None else None
    if author_div is not None:
        for label in author_div.find_all("span", class_="chat-msg-author-label"):
            classes = label.get("class") or []
            if "label-success" in classes:
                kind = badge_kind(label.get_text(strip=True))
                if kind:
                    break
    if kind:
        remember(author_id, kind)
        return kind
    return known_kind(author_id)


def is_resolution_notice(text: str | None) -> bool:
    return bool(_RESOLVED_RE.search(str(text or "")))


def dispute_open(history: list[dict]) -> bool:
    last_staff = -1
    for index, item in enumerate(history or []):
        if item.get("staff"):
            last_staff = index
    if last_staff < 0:
        return False
    for item in history[last_staff + 1:]:
        try:
            system = int(str(item.get("author_id"))) == 0
        except (TypeError, ValueError):
            system = False
        if system and is_resolution_notice(item.get("text")):
            return False
    return True
