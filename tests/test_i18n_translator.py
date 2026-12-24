from __future__ import annotations

import asyncio

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity

from telegram.locales import translator
from telegram.locales.translator import Catalog

CATALOG = Catalog(
    {
        "Настройки": "Settings",
        "Включено": "Enabled",
        "Выключено": "Disabled",
        "Сумма:": "Amount:",
        "‹ Назад": "‹ Back",
        "📦 <b>Заказ #{0}</b>": "📦 <b>Order #{0}</b>",
        "● Статус: {0}": "● Status: {0}",
        "Осталось {0} из {1}": "{1} total, {0} left",
        "Шаблон: {{order_id}} — {0}": "Template: {{order_id}} — {0}",
        "Уведомления": "Notifications",
    }
)


def test_exact_line_and_whitespace_kept() -> None:
    assert CATALOG.text("  Настройки ") == "  Settings "


def test_template_keeps_values_and_reorders() -> None:
    assert CATALOG.text("📦 <b>Заказ #A1B2</b>") == "📦 <b>Order #A1B2</b>"
    assert CATALOG.text("Осталось 3 из 10") == "10 total, 3 left"


def test_value_that_is_a_known_phrase_is_translated_too() -> None:
    assert CATALOG.text("● Статус: Включено") == "● Status: Enabled"


def test_unknown_values_stay_as_is() -> None:
    assert CATALOG.text("● Статус: Аренда аккаунта") == "● Status: Аренда аккаунта"
    assert CATALOG.text("Аренда аккаунта Steam") == "Аренда аккаунта Steam"


def test_multiline_text_translated_line_by_line() -> None:
    text = "📦 <b>Заказ #7</b>\n\n● Статус: Выключено\nпокупатель пишет по-русски"
    assert CATALOG.text(text) == (
        "📦 <b>Order #7</b>\n\n● Status: Disabled\nпокупатель пишет по-русски"
    )


def test_phrase_inside_tags_and_symbols() -> None:
    assert CATALOG.text("<b>Настройки</b>: <code>Включено</code>") == (
        "<b>Settings</b>: <code>Enabled</code>"
    )
    assert CATALOG.text("🔔 Уведомления:") == "🔔 Notifications:"


def test_label_glued_to_value() -> None:
    assert CATALOG.text("Сумма: 150 ₽") == "Amount: 150 ₽"


GLUED = Catalog(
    {
        "Владелец": "Owner",
        "{0} дня": "{0} days",
        "🔥 ХИТ": "🔥 HIT",
        "Доступность": "Availability",
        "нет": "no",
        "📈 <b>Уровни:</b> <code>": "📈 <b>Levels:</b> <code>",
        "🗓 Подключён: <code>{0}</code>": "🗓 Connected: <code>{0}</code>",
    },
    at_word="at",
)


def test_glued_phrases() -> None:
    assert GLUED.text("@nick · Владелец") == "@nick · Owner"
    assert GLUED.text("3 дня — 99 ₽ (🔥 ХИТ)") == "3 days — 99 ₽ (🔥 HIT)"
    assert GLUED.text("Доступность: да → нет") == "Availability: да → no"
    assert GLUED.text("📈 <b>Уровни:</b> <code>0 → 20%</code>") == "📈 <b>Levels:</b> <code>0 → 20%</code>"
    assert GLUED.text("🗓 Подключён: <code>30.10.2026 в 19:45</code>") == (
        "🗓 Connected: <code>30.10.2026 at 19:45</code>"
    )
    assert GLUED.text("Аренда аккаунта · Steam") == "Аренда аккаунта · Steam"


def test_literal_braces() -> None:
    assert CATALOG.text("Шаблон: {order_id} — Включено") == "Template: {order_id} — Enabled"


@pytest.fixture
def english(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(translator, "get_catalog", lambda lang: CATALOG if lang == "en" else None)
    translator.translate.cache_clear()
    yield
    translator.translate.cache_clear()


def _markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="‹ Назад", callback_data="back")]]
    )


def test_method_text_caption_and_buttons(english) -> None:
    message = SendMessage(chat_id=1, text="Настройки", reply_markup=_markup())
    translator.translate_method(message, "en")
    assert message.text == "Settings"
    markup = message.reply_markup
    assert isinstance(markup, InlineKeyboardMarkup)
    assert markup.inline_keyboard[0][0].text == "‹ Back"
    assert markup.inline_keyboard[0][0].callback_data == "back"

    photo = SendPhoto(chat_id=1, photo="file-id", caption="Включено")
    translator.translate_method(photo, "en")
    assert photo.caption == "Enabled"


def test_text_with_entities_is_not_touched(english) -> None:
    message = SendMessage(
        chat_id=1,
        text="Настройки",
        entities=[MessageEntity(type="bold", offset=0, length=9)],
    )
    translator.translate_method(message, "en")
    assert message.text == "Настройки"


class _Session:
    def __init__(self) -> None:
        self.middlewares = []

    def middleware(self, middleware) -> None:
        self.middlewares.append(middleware)


class _Bot:
    def __init__(self) -> None:
        self.session = _Session()


def _send(method, lang_by_user: dict[int, str], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(translator, "_language_for", lambda user_id: lang_by_user.get(user_id, "ru"))
    bot = _Bot()
    translator.install(bot)
    middleware = bot.session.middlewares[0]
    sent = []

    async def make_request(_bot, request):
        sent.append(request)
        return True

    asyncio.run(middleware(make_request, bot, method))
    return sent[0]


def test_middleware_uses_language_of_chat(english, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _send(EditMessageText(chat_id=5, message_id=1, text="Настройки"), {5: "en"}, monkeypatch)
    assert sent.text == "Settings"
    russian = _send(SendMessage(chat_id=6, text="Настройки"), {5: "en"}, monkeypatch)
    assert russian.text == "Настройки"


def test_callback_answer_uses_user_of_update(english, monkeypatch: pytest.MonkeyPatch) -> None:
    token = translator.set_current_user(5)
    try:
        sent = _send(AnswerCallbackQuery(callback_query_id="q", text="Включено"), {5: "en"}, monkeypatch)
    finally:
        translator.reset_current_user(token)
    assert sent.text == "Enabled"


def test_no_translate_keeps_broadcast_text(english, monkeypatch: pytest.MonkeyPatch) -> None:
    with translator.no_translate():
        sent = _send(SendMessage(chat_id=5, text="Настройки"), {5: "en"}, monkeypatch)
    assert sent.text == "Настройки"
