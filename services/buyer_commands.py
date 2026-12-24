from __future__ import annotations

import re


def normalize_buyer_command(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def match_buyer_command(
    message: str | None,
    command: str | None,
) -> tuple[bool, str]:
    raw_message = (message or "").strip()
    command_words = normalize_buyer_command(command).split()
    if not command_words:
        return False, ""
    pattern = r"^" + r"\s+".join(re.escape(word) for word in command_words)
    match = re.match(pattern + r"(?=$|\s|#)", raw_message, flags=re.IGNORECASE)
    if match is None:
        return False, ""
    return True, raw_message[match.end():].strip()
