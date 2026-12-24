from aiogram.types import CallbackQuery

from database.models import AccountStatus
from telegram.keyboards.ui import account_unavailable_keyboard
from telegram.utils import account_unavailable_text


def settings_account_is_available(account) -> bool:
    return (
        account is not None
        and getattr(account, "status", AccountStatus.ACTIVE) == AccountStatus.ACTIVE
    )


async def show_settings_account_unavailable(
    callback: CallbackQuery,
    account_id: int,
) -> None:
    await callback.message.edit_text(
        account_unavailable_text(),
        reply_markup=account_unavailable_keyboard(
            account_id,
            f"set:menu:{account_id}",
        ),
        parse_mode="HTML",
    )
