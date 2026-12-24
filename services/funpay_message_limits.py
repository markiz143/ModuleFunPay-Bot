from __future__ import annotations

import re

FUNPAY_MESSAGE_MAX_CHARS = 1000
FUNPAY_MESSAGE_MAX_LINES = 20


class FunPayMessageLimitError(ValueError):
    pass


def count_lines(text: str | None) -> int:
    value = "" if text is None else str(text)
    return value.count("\n") + 1 if value else 0


def funpay_text_problem(text: str | None, *, reserved_chars: int = 0) -> str | None:
    value = "" if text is None else str(text)
    max_chars = max(0, FUNPAY_MESSAGE_MAX_CHARS - max(0, reserved_chars))
    lines = count_lines(value)
    problems = []
    if len(value) > max_chars:
        problems.append(f"● Символов: {len(value)} (максимум {max_chars})")
    if lines > FUNPAY_MESSAGE_MAX_LINES:
        problems.append(f"● Строк: {lines} (максимум {FUNPAY_MESSAGE_MAX_LINES}, пустые тоже считаются)")
    if not problems:
        return None
    return "\n".join(["⚠️ Слишком длинный текст для FunPay", *problems])


def validate_funpay_message(text: str | None, *, reserved_chars: int = 0) -> str:
    value = "" if text is None else str(text)
    problem = funpay_text_problem(value, reserved_chars=reserved_chars)
    if problem:
        raise FunPayMessageLimitError(problem)
    return value


def split_funpay_message(
    message: str | None,
    *,
    max_chars: int = FUNPAY_MESSAGE_MAX_CHARS,
    max_lines: int = FUNPAY_MESSAGE_MAX_LINES,
) -> list[str]:
    text = str(message or "").strip()
    if not text:
        return []

    def fits(value: str) -> bool:
        return len(value) <= max_chars and value.count("\n") + 1 <= max_lines

    def split_oversized_block(block: str) -> list[str]:
        pieces: list[str] = []
        current = ""
        for raw_line in block.splitlines() or [block]:
            words = raw_line.split()
            line_parts: list[str] = []
            line = ""
            for word in words:
                candidate = f"{line} {word}".strip()
                if line and len(candidate) > max_chars:
                    line_parts.append(line)
                    line = word
                else:
                    line = candidate
            if line or not words:
                line_parts.append(line)

            for line_part in line_parts:
                candidate = f"{current}\n{line_part}".strip() if current else line_part
                if current and not fits(candidate):
                    pieces.append(current)
                    current = line_part
                else:
                    current = candidate
        if current:
            pieces.append(current)
        return pieces

    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    chunks: list[str] = []
    current = ""
    for block in blocks:
        parts = [block] if fits(block) else split_oversized_block(block)
        for part in parts:
            candidate = f"{current}\n\n{part}" if current else part
            if current and not fits(candidate):
                chunks.append(current)
                current = part
            else:
                current = candidate
    if current:
        chunks.append(current)
    return chunks
