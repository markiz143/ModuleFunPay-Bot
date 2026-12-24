from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.methods import EditMessageText, SendMessage

from telegram import expandable_quotes as eq

LONG = "\n".join(f"Строка {i}" for i in range(8))


def _bot():
    return Bot("1:A", default=DefaultBotProperties(parse_mode="HTML"))


def test_long_quote_becomes_expandable_short_stays():
    text = f"<b>Текущий шаблон:</b>\n<blockquote>{LONG}</blockquote>\n<blockquote>коротко</blockquote>"
    out = eq.make_long_quotes_expandable(text)
    assert out.count("<blockquote expandable>") == 1
    assert "<blockquote>коротко</blockquote>" in out


def test_long_single_line_by_length_and_inner_tags_kept():
    text = f"<blockquote><code>{'а' * 300}</code></blockquote>"
    assert eq.make_long_quotes_expandable(text) == f"<blockquote expandable><code>{'а' * 300}</code></blockquote>"


def test_already_expandable_untouched():
    text = f"<blockquote expandable>{LONG}</blockquote>"
    assert eq.make_long_quotes_expandable(text) == text


def test_apply_only_for_html_without_entities():
    html_msg = EditMessageText(chat_id=1, message_id=1, text=f"<blockquote>{LONG}</blockquote>")
    plain = SendMessage(chat_id=1, text=f"<blockquote>{LONG}</blockquote>", parse_mode=None)
    eq.apply(html_msg, _bot())
    eq.apply(plain, _bot())
    assert "expandable" in html_msg.text
    assert "expandable" not in plain.text
