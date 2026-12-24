from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


INLINE_SEPARATOR = "────────────"


NOTIFICATION_TYPES = [
    ("notify_new_order", "📦", "Новый заказ"),
    ("notify_new_message", "💬", "Новое сообщение"),
    ("notify_order_confirmed", "✅", "Заказ подтверждён"),
    ("notify_item_delivered", "📤", "Товар выдан"),
    ("notify_review", "⭐", "Оставлен отзыв"),
    ("notify_low_stock_warning", "⚠️", "Товар заканчивается"),
    ("notify_low_stock", "📭", "Товар закончился"),
    ("notify_reminder_sent", "🔔", "Напоминание отправлено"),
    ("notify_account_down", "⛔", "Аккаунт выключился"),
    ("notify_account_restored", "✅", "Аккаунт восстановлен"),
    ("notify_proxy_down", "🔌", "Прокси выключился"),
    ("notify_proxy_restored", "🌐", "Прокси восстановлен"),
    ("notify_lot_raised", "🚀", "Лот поднят"),
    ("notify_daily_report", "📊", "Дневной отчёт"),
    ("notify_auto_withdrawal", "💸", "Автовывод"),
    ("notify_refund", "↩️", "Возврат средств"),
    ("notify_auto_refund", "🔁", "Автовозврат"),
]


class NotificationsKeyboards:
    PREFIX_NTF = "set_ntf"

    @staticmethod
    def notifications_menu(account_id: int, settings, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        type_labels = {
            "notify_new_order": s.notif_type_new_order,
            "notify_new_message": s.notif_type_new_message,
            "notify_order_confirmed": s.notif_type_order_confirmed,
            "notify_item_delivered": s.notif_type_item_delivered,
            "notify_review": s.notif_type_review,
            "notify_low_stock_warning": s.notif_type_low_stock_warning,
            "notify_low_stock": s.notif_type_low_stock,
            "notify_reminder_sent": s.notif_type_reminder_sent,
            "notify_account_down": s.notif_type_account_down,
            "notify_account_restored": s.notif_type_account_restored,
            "notify_proxy_down": s.notif_type_proxy_down,
            "notify_proxy_restored": s.notif_type_proxy_restored,
            "notify_lot_raised": s.notif_type_lot_raised,
            "notify_daily_report": s.notif_type_daily_report,
            "notify_auto_withdrawal": s.notif_type_auto_withdrawal,
            "notify_auto_refund": s.notif_type_auto_refund,
        }
        buttons: dict[str, InlineKeyboardButton] = {}
        for field, emoji, label in NOTIFICATION_TYPES:
            label = type_labels.get(field, label)
            val = getattr(settings, field, False)
            status = s.btn_enabled_status if val else s.btn_disabled_status
            buttons[field] = InlineKeyboardButton(
                text=f"{emoji} {label:<22} {status}",
                callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:toggle:{account_id}:{field}",
            )
        for row_fields in (
            ("notify_new_order", "notify_new_message"),
            ("notify_order_confirmed", "notify_item_delivered"),
            ("notify_review", "notify_low_stock_warning"),
            ("notify_low_stock", "notify_reminder_sent"),
            ("notify_account_down", "notify_account_restored"),
            ("notify_proxy_down", "notify_proxy_restored"),
            ("notify_lot_raised", "notify_daily_report"),
            ("notify_refund", "notify_auto_refund"),
            ("notify_auto_withdrawal",),
        ):
            builder.row(*(buttons[field] for field in row_fields))
        builder.row(
            InlineKeyboardButton(
                text=INLINE_SEPARATOR,
                callback_data=(
                    f"{NotificationsKeyboards.PREFIX_NTF}:noop:{account_id}"
                ),
            ),
        )
        builder.row(
            InlineKeyboardButton(
                text=s.notif_all_on_btn,
                callback_data=(
                    f"{NotificationsKeyboards.PREFIX_NTF}:all_on:{account_id}"
                ),
                style="success",
            ),
            InlineKeyboardButton(
                text=s.notif_all_off_btn,
                callback_data=(
                    f"{NotificationsKeyboards.PREFIX_NTF}:all_off:{account_id}"
                ),
                style="danger",
            ),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_settings_btn,
                                 callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back, callback_data=f"set:menu:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("notifications")
    def notification_settings(account_id: int, dnd_enabled: bool,
                              fmt: str, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        dnd_s = s.btn_enabled_status if dnd_enabled else s.btn_disabled_status
        fmt_label = s.notif_format_detailed if fmt == "detailed" else s.notif_format_brief
        builder.button(text=s.notif_dnd_btn.format(status=dnd_s),
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:dnd:{account_id}")
        builder.button(text=s.notif_format_btn.format(label=fmt_label),
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:format:{account_id}")
        builder.button(text=s.notif_report_config_btn,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_config:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def dnd_menu(account_id: int, enabled: bool, start: str,
                 end: str, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.notif_dnd_toggle_off if enabled else s.notif_dnd_toggle_on,
            callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:dnd_toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.notif_dnd_start_btn.format(time=start),
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:dnd_start:{account_id}")
        builder.button(text=s.notif_dnd_end_btn.format(time=end),
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:dnd_end:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}")
        builder.adjust(1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def dnd_time_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:dnd:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def format_select(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.notif_format_detailed_btn,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:fmt_set:{account_id}:detailed")
        builder.button(text=s.notif_format_brief_btn,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:fmt_set:{account_id}:brief")
        builder.button(text=s.btn_back,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def report_time_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_config:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def report_config_menu(account_id: int, settings, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        metrics = [
            ("report_include_orders", "📦", "Заказы"),
            ("report_include_finances", "💰", "Финансы"),
            ("report_include_automation", "📤", "Автоматизация"),
            ("report_include_communication", "💬", "Коммуникация"),
            ("report_include_reviews", "⭐", "Отзывы"),
            ("report_include_items", "📦", "Товары"),
            ("report_include_balance", "💰", "Баланс"),
            ("report_include_top_lots", "📊", "Топ лотов"),
        ]

        metric_labels = {
            "report_include_orders": s.report_metric_orders,
            "report_include_finances": s.report_metric_finances,
            "report_include_automation": s.report_metric_automation,
            "report_include_communication": s.report_metric_communication,
            "report_include_reviews": s.report_metric_reviews,
            "report_include_items": s.report_metric_items,
            "report_include_balance": s.report_metric_balance,
            "report_include_top_lots": s.report_metric_top_lots,
        }

        for field, emoji, label in metrics:
            label = metric_labels.get(field, label)
            val = getattr(settings, field, True)
            status = s.btn_enabled_status if val else s.btn_disabled_status
            builder.button(
                text=f"{emoji} {label} {status}".strip(),
                callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_metric:{account_id}:{field}",
            )

        builder.adjust(4)
        builder.row(
            InlineKeyboardButton(
                text=INLINE_SEPARATOR,
                callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:noop:{account_id}",
            )
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_report_all_on,
                                 callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_all_on:{account_id}"),
            InlineKeyboardButton(text=s.notif_report_all_off,
                                 callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_all_off:{account_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_report_time_btn.format(time=settings.daily_report_time),
                                 callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:report_time:{account_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.btn_back,
                                 callback_data=f"{NotificationsKeyboards.PREFIX_NTF}:settings:{account_id}"),
        )
        return finalize_settings_markup(builder.as_markup())
