import logging
from typing import Optional, Tuple
from aiogram.types import CallbackQuery

logger = logging.getLogger("telegram.callback_validator")


class CallbackValidationError(Exception):
    pass


def parse_callback_data(
    call: CallbackQuery,
    expected_prefix: str,
    expected_parts: int = 2,
    separator: str = ":"
) -> Tuple[str, ...]:
    if not call.data:
        raise CallbackValidationError("Callback data is empty")

    parts = call.data.split(separator)

    if len(parts) < expected_parts:
        raise CallbackValidationError(
            f"Expected at least {expected_parts} parts, got {len(parts)}"
        )

    if parts[0] != expected_prefix:
        raise CallbackValidationError(
            f"Expected prefix '{expected_prefix}', got '{parts[0]}'"
        )

    return tuple(parts[1:])


def parse_account_id(call: CallbackQuery, prefix: str = "acc") -> Optional[int]:
    try:
        parts = parse_callback_data(call, prefix, expected_parts=2)
        return int(parts[0])
    except (CallbackValidationError, ValueError, IndexError) as e:
        logger.warning(f"Failed to parse account_id from '{call.data}': {e}")
        return None


def parse_two_ids(
    call: CallbackQuery,
    prefix: str
) -> Optional[Tuple[int, int]]:
    try:
        parts = parse_callback_data(call, prefix, expected_parts=3)
        return int(parts[0]), int(parts[1])
    except (CallbackValidationError, ValueError, IndexError) as e:
        logger.warning(f"Failed to parse two IDs from '{call.data}': {e}")
        return None


def parse_callback_with_action(
    call: CallbackQuery,
    prefix: str
) -> Optional[Tuple[int, str]]:
    try:
        parts = parse_callback_data(call, prefix, expected_parts=3)
        return int(parts[0]), parts[1]
    except (CallbackValidationError, ValueError, IndexError) as e:
        logger.warning(f"Failed to parse ID and action from '{call.data}': {e}")
        return None


def safe_answer_callback(
    bot,
    call: CallbackQuery,
    text: str = "Ошибка: некорректные данные",
    show_alert: bool = True
) -> None:
    try:
        bot.answer_callback_query(call.id, text, show_alert=show_alert)
    except Exception as e:
        logger.error(f"Failed to answer callback query: {e}")


def validate_and_parse_account_callback(
    bot,
    call: CallbackQuery,
    prefix: str,
    user_id: int
) -> Optional[int]:
    account_id = parse_account_id(call, prefix)

    if account_id is None:
        safe_answer_callback(bot, call, "Ошибка: некорректные данные")
        return None

    return account_id
