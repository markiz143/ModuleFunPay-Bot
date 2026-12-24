from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from database.models import FunPayAccount
from telegram.locales import ru as _ru


class SettingsKeyboards:
    from telegram.keyboards.inline import AccountKeyboards
    PREFIX_ACCOUNT = "set:acc"
    PREFIX_MENU = "set:menu"
    PREFIX_BACK_ACCOUNTS = "set:back_acc"
    PREFIX_BACK_MAIN = "set:back_main"
    PREFIX_GO_ACCOUNTS = "set:go_accounts"

    PREFIX_SALES = "set_so"
    PREFIX_MESSAGES = "set_mc"
    PREFIX_LOTS = "set_lp"
    PREFIX_FINANCES = "set_fin"
    PREFIX_NOTIFICATIONS = "set_ntf"
    PREFIX_OTHER = "set_ot"
    PREFIX_IMPORT_EXPORT = "set_ie"

    @staticmethod
    def account_select(accounts: list[FunPayAccount], s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for account in accounts:
            builder.button(
                text=f"{account.status_emoji} {account.username}",
                callback_data=f"{SettingsKeyboards.PREFIX_ACCOUNT}:{account.id}",
            )
        builder.button(text=s.btn_main_menu, callback_data=SettingsKeyboards.PREFIX_BACK_MAIN)
        builder.adjust(2, 2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def no_accounts(s=None) -> InlineKeyboardMarkup:
        return SettingsKeyboards.AccountKeyboards.accounts_list([], s=s or _ru)

    @staticmethod
    def main_menu(account_id: int, has_multiple_accounts: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.set_sales_orders,
            callback_data=f"{SettingsKeyboards.PREFIX_SALES}:{account_id}",
        )
        builder.button(
            text=s.set_messages_chat,
            callback_data=f"{SettingsKeyboards.PREFIX_MESSAGES}:{account_id}",
        )
        builder.button(
            text=s.set_lots_products,
            callback_data=f"{SettingsKeyboards.PREFIX_LOTS}:{account_id}:open",
        )
        builder.button(
            text=s.set_finances,
            callback_data=f"{SettingsKeyboards.PREFIX_FINANCES}:{account_id}",
        )
        builder.button(
            text=s.set_notifications,
            callback_data=f"{SettingsKeyboards.PREFIX_NOTIFICATIONS}:{account_id}",
        )
        builder.button(
            text=s.set_other,
            callback_data=f"{SettingsKeyboards.PREFIX_OTHER}:menu:{account_id}",
        )
        builder.button(
            text=s.set_import_export,
            callback_data=f"{SettingsKeyboards.PREFIX_IMPORT_EXPORT}:{account_id}",
        )
        builder.adjust(2, 2, 2, 1)
        return finalize_settings_markup(builder.as_markup())
