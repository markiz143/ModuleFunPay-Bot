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
    def account() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [
                styled_button("Подключить ›", "onb:connect", style="success"),
            ],
            [styled_button("» Пропустить", "onb:skip", style="primary")],
        ])
