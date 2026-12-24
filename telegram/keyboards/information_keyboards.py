from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.project_links import COMMUNITY_CHAT_URL, OFFICIAL_CHANNEL_URL, SUPPORT_URL


class InformationKeyboards:
    @staticmethod
    def main() -> InlineKeyboardMarkup:
        def link(text: str, url: str, style: str) -> InlineKeyboardButton:
            return InlineKeyboardButton(text=text, url=url, style=style)

        return InlineKeyboardMarkup(inline_keyboard=[
            [link("📢 Официальный канал", OFFICIAL_CHANNEL_URL, "success")],
            [link("👥 Сообщество", COMMUNITY_CHAT_URL, "success")],
            [
                link("👤 Админ проекта", "https://t.me/wawader01", "primary"),
                link("💬 Поддержка", SUPPORT_URL, "primary"),
            ],
        ])
