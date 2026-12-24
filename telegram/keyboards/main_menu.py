from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
from aiogram.utils.keyboard import ReplyKeyboardBuilder


class MainMenu:
    MY_ACCOUNTS = "👤 Мои аккаунты"
    STATISTICS = "📊 Статистика"
    SETTINGS = "⚙️ Настройки"
    PLUGINS = "🧩 Плагины"

    @staticmethod
    def get_keyboard(user_id: int = None, s=None) -> ReplyKeyboardMarkup:
        if s is None:
            if user_id is not None:
                from telegram.locales import get_strings
                s = get_strings(user_id)
            else:
                from telegram.locales import ru
                s = ru

        builder = ReplyKeyboardBuilder()

        builder.row(KeyboardButton(text=s.mm_accounts), KeyboardButton(text=s.mm_statistics))
        builder.row(KeyboardButton(text=s.mm_settings), KeyboardButton(text=s.mm_plugins))
        builder.row(KeyboardButton(text=s.mm_info))
        return builder.as_markup(resize_keyboard=True)
