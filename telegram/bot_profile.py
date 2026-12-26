from __future__ import annotations

import logging
from collections.abc import Mapping

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.project_links import SUPPORT_URL
from telegram.locales.translator import translate

logger = logging.getLogger("telegram.bot_profile")
router = Router(name="support")

# None: язык по умолчанию, его видят все, для кого нет отдельного текста.
LANGUAGES: tuple[tuple[str | None, str], ...] = ((None, "ru"), ("en", "en"), ("uk", "uk"))

SHORT_DESCRIPTION = (
    "🤖 Module FunPay - автоматизируй продажи.\n\n"
    "📢 Канал: @ModuleProject\n"
    "👥 Чат: @ModuleProject_chat\n"
    "🧩 Плагины: moduleproject.ru"
)
DESCRIPTION = (
    "🤖 Module FunPay - автоматизируй весь свой магазин.\n\n"
    "📦 Автоматически выдаёт товары сразу после оплаты\n"
    "💬 Отвечает покупателям и на отзывы\n"
    "🚀 Поднимает лоты, добавляет и переносит их\n"
    "💰 Автоматический вывод денег\n"
    "↩️ Возвращает деньги за низкую оценку\n"
    "📊 Подробная статистика аккаунта, лотов и продаж\n"
    "🔔 Все возможные уведомления прямо вам в Telegram\n"
    "👤 Работает с несколькими аккаунтами\n"
    "🏖 Выбор языка, часового пояса, подробные инструкции\n\n"
    "🧩 Подключить плагины: moduleproject.ru\n\n"
    "Нажмите «Старт», чтобы начать."
)


def _commands(lang: str) -> list[tuple[str, str]]:
    return [
        ("start", translate("Главное меню", lang)),
        ("support", translate("Поддержка", lang)),
    ]


async def _fill(read, write, ours: Mapping[str, object]) -> bool:
    """Пишет наши значения. То, что владелец бота настроил сам, не трогает."""
    known = list(ours.values())
    default = await read(None)
    if default and default not in known:
        return False
    changed = False
    for code, lang in LANGUAGES:
        current = default if code is None else await read(code)
        if current == ours[lang] or (current and current not in known):
            continue
        await write(ours[lang], code)
        changed = True
    return changed


async def setup_bot_profile(bot: Bot) -> None:
    async def read_commands(code):
        return [(item.command, item.description) for item in await bot.get_my_commands(language_code=code)]

    async def write_commands(value, code):
        commands = [BotCommand(command=name, description=text) for name, text in value]
        await bot.set_my_commands(commands, language_code=code)

    async def read_short(code):
        return (await bot.get_my_short_description(language_code=code)).short_description

    async def write_short(value, code):
        await bot.set_my_short_description(short_description=value, language_code=code)

    async def read_description(code):
        return (await bot.get_my_description(language_code=code)).description

    async def write_description(value, code):
        await bot.set_my_description(description=value, language_code=code)

    languages = [lang for _, lang in LANGUAGES]
    for name, read, write, ours in (
        ("commands", read_commands, write_commands, {lang: _commands(lang) for lang in languages}),
        ("short description", read_short, write_short,
         {lang: translate(SHORT_DESCRIPTION, lang) for lang in languages}),
        ("description", read_description, write_description,
         {lang: translate(DESCRIPTION, lang) for lang in languages}),
    ):
        try:
            if await _fill(read, write, ours):
                logger.info("Bot %s set", name)
        except Exception as error:
            logger.warning("Bot %s not set, next try at the next start: %s", name, type(error).__name__)


@router.message(Command("support"))
async def show_support(message: Message) -> None:
    await message.answer(
        "💬 <b>Поддержка</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💬 Открыть поддержку", url=SUPPORT_URL, style="success")],
        ]),
        parse_mode="HTML",
    )
