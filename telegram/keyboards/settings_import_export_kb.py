from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


class ImportExportKeyboards:
    PREFIX_IE = "set_ie"

    @staticmethod
    @with_instruction("import_export")
    def ie_menu(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.ie_import_lots,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:import_lots:{account_id}")
        builder.button(text=s.ie_export_lots,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:export_lots:{account_id}")
        builder.button(text=s.ie_import_settings,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:import_settings:{account_id}")
        builder.button(text=s.ie_export_settings,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:export_settings:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"set:menu:{account_id}")
        builder.adjust(2, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_lots_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_lots_result(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def export_lots(account_id: int, lots_count: int, include_secrets: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        secrets_status = s.btn_enabled_status if include_secrets else s.btn_disabled_status
        builder.button(
            text=f"🔒 Копировать товары: {secrets_status}",
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:toggle_secrets:{account_id}"
        )
        builder.button(
            text=s.ie_export_all_lots.format(count=lots_count),
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:do_export_lots:{account_id}"
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}"
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_settings_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_settings_confirm(
        account_id: int,
        *,
        has_changes: bool = True,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if has_changes:
            builder.row(InlineKeyboardButton(
                text=s.ie_preview_changes,
                callback_data=(
                    f"{ImportExportKeyboards.PREFIX_IE}:import_diff:{account_id}:1"
                ),
            ))
            builder.row(InlineKeyboardButton(
                text=s.ie_apply_btn,
                callback_data=(
                    f"{ImportExportKeyboards.PREFIX_IE}:import_apply:{account_id}"
                ),
                style="success",
            ))
        builder.row(InlineKeyboardButton(
            text=s.btn_cancel if has_changes else s.btn_back,
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}",
            style="danger" if has_changes else None,
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_diff_back(
        account_id: int,
        *,
        page: int = 1,
        total_pages: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if total_pages > 1:
            previous_page = max(1, page - 1)
            next_page = min(total_pages, page + 1)
            builder.row(
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=(
                        f"{ImportExportKeyboards.PREFIX_IE}:import_diff:"
                        f"{account_id}:{previous_page}"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page}/{total_pages}",
                    callback_data=(
                        f"{ImportExportKeyboards.PREFIX_IE}:import_diff:"
                        f"{account_id}:{page}"
                    ),
                ),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=(
                        f"{ImportExportKeyboards.PREFIX_IE}:import_diff:"
                        f"{account_id}:{next_page}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
            )
        builder.row(InlineKeyboardButton(
            text=s.ie_apply_btn,
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:import_apply:{account_id}",
            style="success",
        ))
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{ImportExportKeyboards.PREFIX_IE}:import_confirm:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def import_settings_result(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def export_settings(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text="💾 Экспортировать",
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:do_export_settings:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{ImportExportKeyboards.PREFIX_IE}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())
