import pytest

from funpay_api.account import Account
from services.funpay_message_limits import (
    FUNPAY_MESSAGE_MAX_CHARS,
    FunPayMessageLimitError,
    validate_funpay_message,
)


def test_funpay_message_limit_has_20_line_limit():
    assert validate_funpay_message("\n".join("x" for _ in range(20)))
    with pytest.raises(FunPayMessageLimitError, match="21"):
        validate_funpay_message("\n".join("x" for _ in range(21)))


def test_funpay_message_limit_rejects_more_than_1000_characters():
    with pytest.raises(FunPayMessageLimitError, match="1001"):
        validate_funpay_message("x" * (FUNPAY_MESSAGE_MAX_CHARS + 1))


def test_automatic_message_reserves_character_for_bot_marker():
    with pytest.raises(FunPayMessageLimitError, match="999"):
        validate_funpay_message("x" * FUNPAY_MESSAGE_MAX_CHARS, reserved_chars=1)


def test_account_rejects_oversized_message_before_network_request():
    account = Account.__new__(Account)
    account._initiated = True
    account.runner_request = lambda _payload: pytest.fail("network must not be called")

    with pytest.raises(FunPayMessageLimitError):
        account.send_message("chat", "x" * (FUNPAY_MESSAGE_MAX_CHARS + 1))
