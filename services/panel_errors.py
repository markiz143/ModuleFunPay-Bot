from __future__ import annotations

import re

_INSUFFICIENT_BALANCE_PATTERNS = (
    r"\binsufficient\s+(?:funds?|balance|credit|money)\b",
    r"\bnot\s+enough\s+(?:funds?|balance|credit|money)\b",
    r"\bbalance\s+(?:is\s+)?too\s+low\b",
    r"\blow\s+balance\b",
    r"\bнедостаточн(?:о|ый|ая|ые)\s+(?:средств|денег|баланс[а-я]*)\b",
    r"\bне\s+хватает\s+(?:средств|денег|баланс[а-я]*)\b",
    r"\bнизк(?:ий|ого)\s+баланс[а-я]*\b",
)


def is_insufficient_balance_error(message: object) -> bool:
    normalized = re.sub(r"\s+", " ", str(message or "").casefold()).strip()
    return bool(normalized) and any(
        re.search(pattern, normalized, flags=re.IGNORECASE)
        for pattern in _INSUFFICIENT_BALANCE_PATTERNS
    )
