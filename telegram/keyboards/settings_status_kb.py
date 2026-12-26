from hashlib import sha256

from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


def quick_status_token(status: str) -> str:
    return sha256(status.encode("utf-8")).hexdigest()[:12]


class StatusKeyboards:
    PREFIX_STATUS = "set_status"

    @staticmethod
    @with_instruction("seller_status")
    def status_menu(account_id: int, settings, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Отключить" if settings.status_enabled else "▶️ Включить",
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:toggle:{account_id}",
            style="danger" if settings.status_enabled else "success",
        )

        builder.button(
            text=s.status_edit_btn,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:edit:{account_id}"
        )
        builder.button(
            text=s.status_quick_btn,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:quick:{account_id}"
        )
        builder.button(
            text="🕒 Расписание",
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:schedule:{account_id}",
            style="success" if settings.status_schedule_enabled else "danger",
        )
        builder.button(
            text="⌨️ Команда",
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:command:{account_id}",
        )
        builder.button(
            text="👋 В приветствии",
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:in_welcome:{account_id}",
            style="success" if settings.status_in_welcome else "danger",
        )

        builder.button(
            text=s.btn_back,
            callback_data=f"set_mc:{account_id}"
        )

        builder.adjust(1, 2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def schedule_menu(account_id: int, settings, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=(
                "⏸ Отключить"
                if settings.status_schedule_enabled
                else "▶️ Запустить"
            ),
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:schedule_toggle:{account_id}"
            ),
            style="danger" if settings.status_schedule_enabled else "success",
        )
        builder.button(
            text=f"🌅 Начало: {settings.status_schedule_start}",
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:schedule_start:{account_id}"
            ),
        )
        builder.button(
            text=f"🌙 Конец: {settings.status_schedule_end}",
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:schedule_end:{account_id}"
            ),
        )
        builder.button(
            text="☀️ В интервале",
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:schedule_inside:{account_id}"
            ),
        )
        builder.button(
            text="🌙 Вне интервала",
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:schedule_outside:{account_id}"
            ),
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:{account_id}",
        )
        builder.adjust(1, 2, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def quick_statuses_menu(account_id: int, quick_list: list[str], current_status: str = None, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()

        for status in filter(str.strip, quick_list):  # an old version could save an empty one
            status_short = status[:35] + "..." if len(status) > 35 else status
            token = quick_status_token(status)
            builder.button(
                text=status_short,
                callback_data=(
                    f"{StatusKeyboards.PREFIX_STATUS}:quick_detail:"
                    f"{account_id}:{token}"
                ),
                style="success" if status == current_status else "danger",
            )

        builder.button(
            text=s.status_add_quick_btn,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:add_quick:{account_id}"
        )

        builder.button(
            text=s.btn_back,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:{account_id}"
        )

        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def quick_status_detail(
        account_id: int,
        token: str,
        is_active: bool = False,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Отключить" if is_active else "▶️ Включить",
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:set_quick:"
                f"{account_id}:{token}"
            ),
            style="danger" if is_active else "success",
        )
        builder.button(
            text=s.status_edit_quick_btn,
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:edit_quick:"
                f"{account_id}:{token}"
            ),
        )
        builder.button(
            text=s.status_del_quick_btn,
            callback_data=(
                f"{StatusKeyboards.PREFIX_STATUS}:del_quick:"
                f"{account_id}:{token}"
            ),
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{StatusKeyboards.PREFIX_STATUS}:quick:{account_id}"
        )

        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def cancel_input(
        account_id: int,
        quick_token: str | None = None,
        return_to: str | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        if quick_token is not None:
            callback_data = (
                f"{StatusKeyboards.PREFIX_STATUS}:quick_detail:"
                f"{account_id}:{quick_token}"
            )
        elif return_to:
            callback_data = (
                f"{StatusKeyboards.PREFIX_STATUS}:{return_to}:{account_id}"
            )
        else:
            callback_data = f"{StatusKeyboards.PREFIX_STATUS}:{account_id}"
        builder.button(
            text=s.btn_cancel,
            callback_data=callback_data,
        )
        return finalize_settings_markup(builder.as_markup())
