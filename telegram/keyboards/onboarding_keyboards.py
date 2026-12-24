from aiogram.types import InlineKeyboardMarkup

from telegram.keyboards.ui import styled_button


class OnboardingKeyboards:
    PREFIX = "onb"

    @staticmethod
    def language() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                styled_button("🇷🇺", "onb:language:ru", style="primary"),
                styled_button("🇺🇸", "onb:language:en", style="primary"),
                styled_button("🇺🇦", "onb:language:uk", style="primary"),
            ],
        ])

    @staticmethod
    def welcome() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                styled_button("Далее ›", "onb:account", style="success"),
            ],
            [styled_button("» Пропустить", "onb:skip", style="primary")],
        ])

    @staticmethod
    def account() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                styled_button("‹ Назад", "onb:welcome"),
                styled_button("Подключить ›", "onb:connect", style="success"),
            ],
            [styled_button("» Пропустить", "onb:skip", style="primary")],
        ])
