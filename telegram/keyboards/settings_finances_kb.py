from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


SBP_BANKS = [
    "Сбербанк", "Т-Банк", "Альфа-Банк", "ВТБ", "Озон Банк",
    "ЮМани", "Почта Банк", "МТС-Банк", "Яндекс", "Райффайзен Банк",
]

SBP_BANK_IDS = {
    "Сбербанк":        "100000000001",
    "Т-Банк":          "100000000004",
    "Альфа-Банк":      "100000000008",
    "ВТБ":             "100000000005",
    "Озон Банк":       "100000000099",
    "ЮМани":           "100000000025",
    "Почта Банк":      "100000000016",
    "МТС-Банк":        "100000000017",
    "Яндекс":          "100000000111",
    "Райффайзен Банк": "100000000007",
}


class FinancesKeyboards:
    PREFIX_FIN = "set_fin"
    PREFIX_WD = "set_wd"
    PREFIX_BN = "set_bn"
    PREFIX_FR = "set_fr"

    @staticmethod
    def finances_menu(account_id: int, wd_enabled: bool,
                      bn_enabled: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        wd_s = s.btn_enabled_status if wd_enabled else s.btn_disabled_status
        bn_s = s.btn_enabled_status if bn_enabled else s.btn_disabled_status
        builder.button(text=s.fin_auto_withdrawal.format(status=wd_s),
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}")
        builder.button(text=s.fin_balance_notification.format(status=bn_s),
                       callback_data=f"{FinancesKeyboards.PREFIX_BN}:{account_id}")
        builder.button(text=s.fin_report,
                       callback_data=f"{FinancesKeyboards.PREFIX_FR}:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"set:menu:{account_id}")
        builder.adjust(2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("auto_withdrawal")
    def withdrawal_menu(account_id: int, enabled: bool, method: str | None,
                        min_amount: int, reserve: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=(
                s.fin_withdrawal_stop_btn
                if enabled
                else s.fin_withdrawal_start_btn
            ),
            callback_data=f"{FinancesKeyboards.PREFIX_WD}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.fin_withdrawal_settings_btn,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:method:{account_id}")
        builder.button(text=s.fin_min_amount_btn.format(amount=min_amount),
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:min:{account_id}")
        builder.button(text=s.fin_schedule_btn,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:schedule:{account_id}")
        builder.button(text=s.fin_reserve_btn.format(reserve=reserve),
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:reserve:{account_id}")
        builder.button(text=s.fin_history_btn,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{FinancesKeyboards.PREFIX_FIN}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def withdrawal_method_select(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.fin_method_sbp,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:sbp:{account_id}")
        builder.button(text=s.fin_method_usdt,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:usdt:{account_id}")
        builder.button(text=s.fin_method_card,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:card:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}")
        builder.adjust(2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def card_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:method:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def method_saved(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.fin_back_to_withdrawal,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def sbp_banks(account_id: int, page: int = 1, per_page: int = 6, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        total = len(SBP_BANKS)
        total_pages = (total + per_page - 1) // per_page
        page = max(1, min(page, total_pages))
        start = (page - 1) * per_page
        end = min(start + per_page, total)

        for i in range(start, end):
            builder.button(
                text=f"🏦 {SBP_BANKS[i]}",
                callback_data=f"{FinancesKeyboards.PREFIX_WD}:sbp_bank:{account_id}:{i}",
            )
        builder.adjust(1)

        if total_pages > 1:
            prev_page = max(1, page - 1)
            next_page = min(total_pages, page + 1)
            builder.row(
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{FinancesKeyboards.PREFIX_WD}:sbp:{account_id}:{prev_page}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page}/{total_pages}",
                    callback_data="noop",
                ),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{FinancesKeyboards.PREFIX_WD}:sbp:{account_id}:{next_page}",
                    style="primary" if page < total_pages else None,
                ),
            )

        builder.row(
            InlineKeyboardButton(text=s.btn_cancel,
                                 callback_data=f"{FinancesKeyboards.PREFIX_WD}:method:{account_id}")
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def sbp_phone_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:sbp:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def usdt_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:method:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def min_amount_picker(
        account_id: int,
        current_amount: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [100, 300, 500, 1000, 3000]
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                label = f"{val:,} ₽".replace(",", " ")
                row.append(InlineKeyboardButton(
                    text=label,
                    callback_data=f"{FinancesKeyboards.PREFIX_WD}:min_set:{account_id}:{val}",
                    style="success" if current_amount == val else None,
                ))
            builder.row(*row)
        custom_selected = (
            current_amount is not None
            and current_amount not in presets
        )
        custom_text = s.fin_specify_custom
        if custom_selected:
            current_label = f"{current_amount:,} ₽".replace(",", " ")
            custom_text = f"{custom_text}: {current_label}"
        builder.row(InlineKeyboardButton(
            text=custom_text,
            callback_data=f"{FinancesKeyboards.PREFIX_WD}:min_custom:{account_id}",
            style="success" if custom_selected else None,
        ))
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def min_amount_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:min:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reserve_picker(
        account_id: int,
        current_reserve: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 50, 100, 300, 500]
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                label = f"{val:,} ₽".replace(",", " ")
                row.append(InlineKeyboardButton(
                    text=label,
                    callback_data=f"{FinancesKeyboards.PREFIX_WD}:res_set:{account_id}:{val}",
                    style="success" if current_reserve == val else None,
                ))
            builder.row(*row)
        custom_selected = (
            current_reserve is not None
            and current_reserve not in presets
        )
        custom_text = s.fin_specify_custom
        if custom_selected:
            current_label = f"{current_reserve:,} ₽".replace(",", " ")
            custom_text = f"{custom_text}: {current_label}"
        builder.row(InlineKeyboardButton(
            text=custom_text,
            callback_data=f"{FinancesKeyboards.PREFIX_WD}:res_custom:{account_id}",
            style="success" if custom_selected else None,
        ))
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reserve_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:reserve:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def schedule_picker(account_id: int, schedule: str | None = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        options = (
            ("daily", s.fin_schedule_daily),
            ("weekly", s.fin_schedule_weekly),
            ("monthly", s.fin_schedule_monthly),
            ("on_amount", s.fin_schedule_on_amount),
        )
        for key, text in options:
            builder.button(
                text=text,
                callback_data=(
                    f"{FinancesKeyboards.PREFIX_WD}:"
                    f"sched_set:{account_id}:{key}"
                ),
                style="success" if key == schedule else None,
            )
        builder.button(text=s.btn_back,
                       callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}")
        builder.adjust(2, 1, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def withdrawal_history(
        account_id: int,
        date_filter: str | None = None,
        page: int = 1,
        total_pages: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        date_button = InlineKeyboardButton(
            text=(
                f"📅 {date_filter}"
                if date_filter
                else "🔎 Фильтр по дате"
            ),
            callback_data=(
                f"{FinancesKeyboards.PREFIX_WD}:"
                f"history_date:{account_id}"
            ),
        )
        if date_filter:
            builder.row(
                date_button,
                InlineKeyboardButton(
                    text="❌ Сбросить дату",
                    callback_data=(
                        f"{FinancesKeyboards.PREFIX_WD}:"
                        f"history_date_reset:{account_id}"
                    ),
                )
            )
        else:
            builder.row(date_button)
        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="‹",
                    callback_data=(
                        f"{FinancesKeyboards.PREFIX_WD}:history:"
                        f"{account_id}:{max(1, page - 1)}"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page} / {total_pages}",
                    callback_data=(
                        f"{FinancesKeyboards.PREFIX_WD}:"
                        f"history_page_input:{account_id}:"
                        f"{total_pages}:{page}"
                    ),
                ),
                InlineKeyboardButton(
                    text="›",
                    callback_data=(
                        f"{FinancesKeyboards.PREFIX_WD}:history:"
                        f"{account_id}:{min(total_pages, page + 1)}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
            )
        builder.row(
            InlineKeyboardButton(
                text="🗑 Очистить",
                callback_data=(
                    f"{FinancesKeyboards.PREFIX_WD}:history_clear:{account_id}"
                ),
                style="danger",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{FinancesKeyboards.PREFIX_WD}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def withdrawal_history_page_input_cancel(
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{FinancesKeyboards.PREFIX_WD}:history:"
                f"{account_id}:{current_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def withdrawal_history_date_input_cancel(
        account_id: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{FinancesKeyboards.PREFIX_WD}:history:{account_id}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def balance_menu(account_id: int, enabled: bool,
                     threshold: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        label = f"{threshold:,} ₽".replace(",", " ")
        builder.button(
            text=s.fin_balance_stop_btn if enabled else s.fin_balance_start_btn,
            callback_data=f"{FinancesKeyboards.PREFIX_BN}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.fin_balance_threshold_btn.format(label=label),
                       callback_data=f"{FinancesKeyboards.PREFIX_BN}:threshold:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{FinancesKeyboards.PREFIX_FIN}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def balance_threshold_picker(
        account_id: int,
        current_threshold: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [500, 1000, 3000, 5000, 10000]
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                label = f"{val:,} ₽".replace(",", " ")
                row.append(InlineKeyboardButton(
                    text=label,
                    callback_data=f"{FinancesKeyboards.PREFIX_BN}:thr_set:{account_id}:{val}",
                    style="success" if current_threshold == val else None,
                ))
            builder.row(*row)
        custom_selected = (
            current_threshold is not None
            and current_threshold not in presets
        )
        custom_text = s.fin_specify_custom
        if custom_selected:
            current_label = f"{current_threshold:,} ₽".replace(",", " ")
            custom_text = f"{custom_text}: {current_label}"
        builder.row(InlineKeyboardButton(
            text=custom_text,
            callback_data=f"{FinancesKeyboards.PREFIX_BN}:thr_custom:{account_id}",
            style="success" if custom_selected else None,
        ))
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{FinancesKeyboards.PREFIX_BN}:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def balance_threshold_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{FinancesKeyboards.PREFIX_BN}:threshold:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def report_menu(account_id: int, period: str | None = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        period = period or "month"
        labels = {"today": s.fin_report_today, "week": s.fin_report_week, "month": s.fin_report_month, "all": s.fin_report_all}
        builder = InlineKeyboardBuilder()
        builder.row(*[
            InlineKeyboardButton(
                text=label,
                callback_data=f"{FinancesKeyboards.PREFIX_FR}:{account_id}:{key}",
                style="success" if key == period else None,
            )
            for key, label in labels.items()
        ])
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{FinancesKeyboards.PREFIX_FIN}:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())
