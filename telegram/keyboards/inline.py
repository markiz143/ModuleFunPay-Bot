from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.models import AccountStatus, FunPayAccount
from telegram.keyboards.ui import styled_button
from telegram.locales import ru as _ru


class AccountKeyboards:
    BUY_PROXY_URL = "https://proxy6.net/ru/"

    PREFIX_ACCOUNT = "account"
    PREFIX_PIN = "account_pin"
    PREFIX_ADD = "add_account"
    PREFIX_CHANGE_KEY = "change_key"
    PREFIX_CHANGE_PROXY = "manage_proxy"
    PREFIX_EDIT_PROXY = "edit_proxy"
    PREFIX_DELETE_PROXY = "delete_proxy"
    PREFIX_CONFIRM_DELETE_PROXY = "confirm_delete_proxy"
    PREFIX_CHECK_PROXY = "check_proxy"
    PREFIX_CHECK = "check_account"
    PREFIX_PAUSE = "pause_account"
    PREFIX_CONFIRM_PAUSE = "confirm_pause"
    PREFIX_RESUME = "resume_account"
    PREFIX_DELETE = "delete_account"
    PREFIX_CONFIRM_DELETE = "confirm_delete"
    PREFIX_BACK_LIST = "back_to_list"
    PREFIX_BACK_ACCOUNT = "back_to_account"
    PREFIX_CANCEL = "cancel"
    PREFIX_SKIP_PROXY = "skip_proxy"
    PREFIX_TOGGLE_DATA = "toggle_data"

    @staticmethod
    def accounts_list(
        accounts: list[FunPayAccount], s=None, selected_id: int | None = None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        rows = []
        for account in accounts:
            if account.status == AccountStatus.ACTIVE:
                style = "success"
            elif account.status == AccountStatus.ERROR:
                style = "danger"
            else:
                style = "primary"
            pinned = len(accounts) > 1 and account.id == selected_id
            rows.append([styled_button(
                text=f"📌 {account.username}" if pinned else account.username,
                callback_data=f"{AccountKeyboards.PREFIX_ACCOUNT}:{account.id}",
                style=style,
            )])

        rows.append([styled_button(
            text=s.acc_add_btn,
            callback_data=AccountKeyboards.PREFIX_ADD,
            style="success" if not accounts else None,
        )])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def add_account_cancel(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                s.btn_cancel,
                AccountKeyboards.PREFIX_CANCEL,
                style="danger",
            ),
        ]])

    @staticmethod
    def add_account_proxy_step(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=s.acc_buy_proxy_btn,
                url=AccountKeyboards.BUY_PROXY_URL,
                style="primary",
            )],
            [styled_button(
                s.btn_cancel,
                AccountKeyboards.PREFIX_CANCEL,
                style="danger",
            )],
        ])

    @staticmethod
    def add_account_proxy_error(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[
            [styled_button(
                s.acc_retry_btn,
                AccountKeyboards.PREFIX_ADD,
                style="primary",
            )],
            [styled_button(
                s.btn_cancel,
                AccountKeyboards.PREFIX_CANCEL,
                style="danger",
            )],
        ])

    @staticmethod
    def account_connected(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[
            [styled_button(
                s.acc_go_to_btn,
                f"{AccountKeyboards.PREFIX_ACCOUNT}:{account_id}",
            )],
            [styled_button(s.acc_back_list_btn, AccountKeyboards.PREFIX_BACK_LIST)],
        ])

    @staticmethod
    def connection_error(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(s.acc_retry_btn, AccountKeyboards.PREFIX_ADD, style="primary"),
            styled_button(
                s.btn_cancel,
                AccountKeyboards.PREFIX_CANCEL,
                style="danger",
            ),
        ]])

    @staticmethod
    def account_card(
        account: FunPayAccount, data_hidden: bool = False, s=None, show_select: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        proxy_text = s.acc_change_proxy_btn if account.proxy_encrypted else s.acc_add_proxy_btn
        proxy_prefix = (
            AccountKeyboards.PREFIX_CHANGE_PROXY
            if account.proxy_encrypted
            else AccountKeyboards.PREFIX_EDIT_PROXY
        )

        if account.status == AccountStatus.PAUSED:
            pause_btn = styled_button(
                s.acc_resume_btn,
                f"{AccountKeyboards.PREFIX_RESUME}:{account.id}",
                style="success",
            )
        else:
            pause_btn = styled_button(
                s.acc_pause_btn,
                f"{AccountKeyboards.PREFIX_PAUSE}:{account.id}",
                style="danger",
            )

        rows = []
        if show_select:
            rows.append([styled_button(
                "📌 Выбрать аккаунт",
                f"{AccountKeyboards.PREFIX_PIN}:{account.id}",
                style="success",
            )])
        rows += [
            [
                styled_button(
                    s.acc_change_key_btn,
                    f"{AccountKeyboards.PREFIX_CHANGE_KEY}:{account.id}",
                    style="primary",
                ),
                styled_button(
                    proxy_text,
                    f"{proxy_prefix}:{account.id}",
                    style="primary",
                ),
            ],
            [
                styled_button(
                    s.acc_check_btn,
                    f"{AccountKeyboards.PREFIX_CHECK}:{account.id}",
                    style="primary",
                ),
            ],
        ]
        if account.proxy_encrypted:
            rows.append([styled_button(
                s.acc_show_proxy_btn if data_hidden else s.acc_hide_proxy_btn,
                f"{AccountKeyboards.PREFIX_TOGGLE_DATA}:{account.id}:{int(data_hidden)}:account",
                style="primary",
            )])
        rows.extend([
            [
                pause_btn,
                styled_button(
                    s.acc_delete_btn,
                    f"{AccountKeyboards.PREFIX_DELETE}:{account.id}",
                    style="danger",
                ),
            ],
            [styled_button(s.acc_back_list_btn, AccountKeyboards.PREFIX_BACK_LIST)],
        ])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def change_key_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(s.btn_back, f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}"),
        ]])

    @staticmethod
    def proxy_edit_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                s.btn_back,
                f"{AccountKeyboards.PREFIX_CHANGE_PROXY}:{account_id}",
            ),
        ]])

    @staticmethod
    def manage_proxy(
        account_id: int,
        has_proxy: bool = True,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        rows = []
        if has_proxy:
            rows.append([
                styled_button(
                    s.acc_edit_proxy_btn,
                    f"{AccountKeyboards.PREFIX_EDIT_PROXY}:{account_id}",
                    style="primary",
                ),
                styled_button(
                    s.acc_check_proxy_btn,
                    f"{AccountKeyboards.PREFIX_CHECK_PROXY}:{account_id}",
                    style="primary",
                ),
            ])
        else:
            rows.append([styled_button(
                s.acc_add_proxy_btn,
                f"{AccountKeyboards.PREFIX_EDIT_PROXY}:{account_id}",
                style="success",
            )])
        rows.append([styled_button(
            s.btn_back,
            f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}",
        )])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def check_result(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[
            [styled_button(
                s.acc_check_again_btn,
                f"{AccountKeyboards.PREFIX_CHECK}:{account_id}",
                style="primary",
            )],
            [styled_button(
                s.btn_back,
                f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}",
            )],
        ])

    @staticmethod
    def pause_confirm(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                s.acc_pause_confirm_btn,
                f"{AccountKeyboards.PREFIX_CONFIRM_PAUSE}:{account_id}",
                style="danger",
            ),
            styled_button(s.btn_cancel, f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}"),
        ]])

    @staticmethod
    def delete_proxy_confirm(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                s.acc_confirm_delete_proxy_btn,
                f"{AccountKeyboards.PREFIX_CONFIRM_DELETE_PROXY}:{account_id}",
                style="danger",
            ),
            styled_button(s.btn_cancel, f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}"),
        ]])

    @staticmethod
    def delete_confirm(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                s.acc_delete_confirm_btn,
                f"{AccountKeyboards.PREFIX_CONFIRM_DELETE}:{account_id}",
                style="danger",
            ),
            styled_button(s.btn_cancel, f"{AccountKeyboards.PREFIX_BACK_ACCOUNT}:{account_id}"),
        ]])

    @staticmethod
    def back_to_list(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        return InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(s.acc_back_list_btn, AccountKeyboards.PREFIX_BACK_LIST),
        ]])
