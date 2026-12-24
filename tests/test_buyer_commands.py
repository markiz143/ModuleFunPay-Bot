from services.buyer_commands import match_buyer_command, normalize_buyer_command


def test_normalize_buyer_command_preserves_configured_exclamation():
    assert normalize_buyer_command("!Статус") == "!статус"
    assert normalize_buyer_command(" статус ") == "статус"


def test_match_buyer_command_preserves_configured_form_and_argument():
    assert match_buyer_command("!статус #ABC123", "!статус") == (
        True,
        "#ABC123",
    )
    assert match_buyer_command("статус #ABC123", "статус") == (
        True,
        "#ABC123",
    )
    assert match_buyer_command("статус #ABC123", "!статус") == (False, "")
    assert match_buyer_command("!статус #ABC123", "статус") == (False, "")


def test_match_buyer_command_supports_multiword_commands():
    assert match_buyer_command("получить   код #A1", "получить код") == (
        True,
        "#A1",
    )


def test_match_buyer_command_requires_a_word_boundary():
    assert match_buyer_command("кодекс", "код") == (False, "")
    assert match_buyer_command("статусный", "статус") == (False, "")


def test_match_buyer_command_preserves_case_sensitive_payload():
    assert match_buyer_command(
        'аренда "Astral Shard #4152"',
        "аренда",
    ) == (True, '"Astral Shard #4152"')
