from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru
from telegram.instructions import with_instruction


def _gray_callback(
    markup: InlineKeyboardMarkup,
    callback_data: str,
) -> InlineKeyboardMarkup:
    rows = [
        [
            (
                button.model_copy(update={"style": None})
                if button.callback_data == callback_data
                else button
            )
            for button in row
        ]
        for row in markup.inline_keyboard
    ]
    return markup.model_copy(update={"inline_keyboard": rows})


class SalesKeyboards:
    PREFIX_SALES = "set_so"
    PREFIX_SALES_ORDERS_PAGE_INPUT = "set_so_orders_page_input"
    PREFIX_AD = "set_ad"
    PREFIX_RV = "set_rv"
    PREFIX_AF = "set_af"
    PREFIX_RM = "set_rm"

    @staticmethod
    def sales_menu(account_id: int, ad_enabled: bool, rv_enabled: bool, rm_enabled: bool, active_orders_count: int = 0, af_enabled: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        ad_status = s.btn_enabled_status if ad_enabled else s.btn_disabled_status
        rv_status = s.btn_enabled_status if rv_enabled else s.btn_disabled_status
        af_status = s.btn_enabled_status if af_enabled else s.btn_disabled_status
        rm_status = s.btn_enabled_status if rm_enabled else s.btn_disabled_status
        builder.button(
            text=s.sales_auto_delivery.format(status=ad_status),
            callback_data=f"{SalesKeyboards.PREFIX_AD}:{account_id}",
        )
        builder.button(
            text=s.sales_reviews.format(status=rv_status),
            callback_data=f"{SalesKeyboards.PREFIX_RV}:{account_id}",
        )
        builder.button(
            text=s.sales_auto_refund.format(status=af_status),
            callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
        )
        builder.button(
            text=s.sales_reminders.format(status=rm_status),
            callback_data=f"{SalesKeyboards.PREFIX_RM}:{account_id}",
        )
        orders_text = s.sales_active_orders.format(count=active_orders_count) if active_orders_count else s.sales_active_orders_empty
        builder.button(
            text=orders_text,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"set:menu:{account_id}",
        )
        builder.adjust(2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("auto_delivery")
    def auto_delivery_menu(account_id: int, enabled: bool, lots_count: int,
                           today_count: int, delay: int, delay_random_min: int,
                           delay_random_max: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Остановить" if enabled else "▶️ Запустить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(
            text=f"📦 Лоты с выдачей ({lots_count})",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
        )
        builder.button(
            text=s.ad_delivery_template_btn,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:template:{account_id}",
        )

        if delay_random_max and delay_random_max > delay_random_min:
            delay_text = f"{delay_random_min}-{delay_random_max} сек"
        else:
            delay_text = SalesKeyboards._format_seconds_delay(delay)
        builder.button(
            text=f"{s.ad_delivery_delay_btn}: {delay_text}",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:delay:{account_id}",
        )

        builder.button(
            text="📜 Логи",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:log:{account_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
        )
        builder.adjust(1, 1, 1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def product_search(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def configured_lot_search(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def configured_lot_search_results(
        account_id: int,
        lots: list,
        page: int,
        total_pages: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        for lot in lots:
            lot_id = lot["lot_id"]
            count = int(lot.get("count") or 0)
            suffix = f" • {count} шт."
            max_name_len = 35 - len(suffix)
            name = str(lot.get("lot_name") or f"Лот #{lot_id}")
            if len(name) > max_name_len:
                name = name[:max_name_len - 1] + "…"
            builder.button(
                text=f"📦 {name}{suffix}",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AD}:lot:"
                    f"{account_id}:{lot_id}:1"
                ),
                style="success" if lot.get("enabled", True) else "danger",
            )

        builder.adjust(1)
        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:configured_search_page:"
                        f"{account_id}:1"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:configured_search_page:"
                        f"{account_id}:{max(1, page - 1)}"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page}/{total_pages}",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:"
                        f"configured_search_page_input:{account_id}:"
                        f"{total_pages}:{page}"
                    ),
                ),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:configured_search_page:"
                        f"{account_id}:{min(total_pages, page + 1)}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:configured_search_page:"
                        f"{account_id}:{total_pages}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
            )

        builder.row(
            InlineKeyboardButton(
                text="🔍 Новый поиск",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AD}:configured_search:{account_id}"
                ),
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
            )
        )
        search_callback = f"{SalesKeyboards.PREFIX_AD}:configured_search:{account_id}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            search_callback,
        )

    @staticmethod
    def configured_lot_search_page_cancel(
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{SalesKeyboards.PREFIX_AD}:configured_search_page:"
                f"{account_id}:{current_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_found(account_id: int, lot_id: int, lot_name: str, count: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=f"📦 {lot_name} ({count} шт.)",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def products_management(account_id: int, lots: list, page: int,
                            total_pages: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        for lot in lots:
            lot_id = lot["lot_id"]
            count = lot.get("count", 0)

            try:
                count = int(count) if count is not None else 0
            except (ValueError, TypeError):
                count = 0

            suffix = f" • {count} шт."
            max_name_len = 35 - len(suffix)

            name = lot["lot_name"]
            if len(name) > max_name_len:
                name = name[:max_name_len - 1] + "…"

            button_text = f"📦 {name}{suffix}"
            builder.button(
                text=button_text,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}:{page}",
                style="success" if lot.get("enabled", True) else "danger",
            )

        builder.adjust(1)

        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}:1",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}:{max(1, page - 1)}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(text=f"{page}/{total_pages}",
                                     callback_data=f"{SalesKeyboards.PREFIX_AD}:products_page_input:{account_id}:{total_pages}"),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}:{min(total_pages, page + 1)}",
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}:{total_pages}",
                    style="primary" if page < total_pages else None,
                ),
            )

        builder.row(
            InlineKeyboardButton(
                text="➕ Добавить товар",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:search_lot:{account_id}",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text="🔍 Поиск",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AD}:configured_search:{account_id}"
                ),
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:{account_id}",
            )
        )
        search_callback = f"{SalesKeyboards.PREFIX_AD}:configured_search:{account_id}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            search_callback,
        )

    @staticmethod
    def lot_detail(account_id: int, lot_id: int, count: int, enabled: bool,
                   multi_delivery: bool = False, quantity_delivery: bool = True,
                   deactivate_on_zero: bool = True,
                   back_to_lot_page: int | None = None,
                   page: int = 1, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        toggle_text = "⏸ Остановить" if enabled else "▶️ Запустить"
        builder.button(
            text=toggle_text,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_toggle:{account_id}:{lot_id}",
            style="danger" if enabled else "success",
        )

        if enabled:
            builder.button(
                text="➕ Добавить товары",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:add:{account_id}:{lot_id}",
            )
            builder.button(
                text=f"📋 Посмотреть товары ({count})",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:1",
            )
            builder.button(
                text="📝 Шаблон выдачи",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_template:{account_id}:{lot_id}",
            )
            builder.button(
                text="💬 Сообщение после выдачи",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}",
            )

        if enabled:
            builder.button(
                text="🔁 Многоразовая выдача",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:multi:{account_id}:{lot_id}",
                style="success" if multi_delivery else "danger",
            )

            builder.button(
                text="📴 Деактивация при 0 товаров",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:deactivate:{account_id}:{lot_id}",
                style="success" if deactivate_on_zero else "danger",
            )

        builder.button(
            text="❌ Удалить лот из автовыдачи",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:del_lot_confirm:{account_id}:{lot_id}",
        )

        if back_to_lot_page is not None:
            back_cb = (
                f"set_lots:lot:{account_id}:{lot_id}:{back_to_lot_page}"
            )
        else:
            back_cb = f"{SalesKeyboards.PREFIX_AD}:products:{account_id}:{page}"
        builder.button(
            text=s.btn_back,
            callback_data=back_cb,
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def add_products(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def products_added(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="➕ Добавить ещё",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:add:{account_id}:{lot_id}",
        )
        builder.button(
            text="‹ Назад",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def products_list(account_id: int, lot_id: int, page: int,
                      total_pages: int, products: list = None, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        if products:
            offset = (page - 1) * 6
            del_buttons = []
            for i, p in enumerate(products, start=offset + 1):
                del_buttons.append(InlineKeyboardButton(
                    text=f"🗑 {i}",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:del_product:{account_id}:{p.id}:{lot_id}:{page}",
                ))
            for j in range(0, len(del_buttons), 3):
                builder.row(*del_buttons[j:j+3])

        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:1",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:{max(1, page - 1)}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(text=f"{page}/{total_pages}", callback_data="noop"),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:{min(total_pages, page + 1)}",
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:{total_pages}",
                    style="primary" if page < total_pages else None,
                ),
            )

        if products:
            builder.row(
                InlineKeyboardButton(
                    text="🗑 Очистить все товары",
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:clear_confirm:{account_id}:{lot_id}",
                    style="danger",
                )
            )

        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_template(account_id: int, lot_id: int, has_template: bool,
                     s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="✏️ Изменить шаблон",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:edit_lot_tpl:{account_id}:{lot_id}",
        )
        if has_template:
            builder.button(
                text="🔄 Сбросить",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:clear_lot_tpl:{account_id}:{lot_id}",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_template_cancel(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_template:{account_id}:{lot_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_post_message(account_id: int, lot_id: int, has_message: bool,
                         message_enabled: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if has_message:
            builder.button(
                text="⏸ Отключить" if message_enabled else "▶️ Включить",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_post_toggle:{account_id}:{lot_id}",
                style="danger" if message_enabled else "success",
            )
        builder.button(
            text="✏️ Изменить сообщение" if has_message else "➕ Добавить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:edit_lot_post:{account_id}:{lot_id}",
        )
        if has_message:
            builder.button(
                text="🗑 Удалить сообщение",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:clear_lot_post:{account_id}:{lot_id}",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_post_message_cancel(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def clear_lot_post_message_confirm(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="🗑 Да, удалить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:clear_lot_post_confirm:{account_id}:{lot_id}",
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}",
        )
        builder.adjust(2)
        cancel_callback = (
            f"{SalesKeyboards.PREFIX_AD}:lot_post_msg:{account_id}:{lot_id}"
        )
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def products_page_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:products:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def clear_products_confirm(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="🗑 Да, очистить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:clear:{account_id}:{lot_id}",
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:1",
        )
        builder.adjust(2)
        cancel_callback = (
            f"{SalesKeyboards.PREFIX_AD}:view:{account_id}:{lot_id}:1"
        )
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def delete_lot_confirm(account_id: int, lot_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="❌ Да, удалить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:del_lot:{account_id}:{lot_id}",
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}",
        )
        builder.adjust(2)
        cancel_callback = f"{SalesKeyboards.PREFIX_AD}:lot:{account_id}:{lot_id}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def delivery_template(
        account_id: int,
        s=None,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="✏️ Изменить шаблон",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:edit_template:{account_id}",
            style="primary",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:reset_template:{account_id}",
                style="danger",
            )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:{account_id}",
            )
        )
        builder.adjust(2 if has_custom else 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def edit_template_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:template:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def delivery_delay(
        account_id: int,
        current_delay: int = 0,
        current_delay_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 5, 10, 15, 30, 60]
        is_random = bool(current_delay_max and current_delay_max > current_delay)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                selected = not is_random and current_delay == val
                row.append(InlineKeyboardButton(
                    text=SalesKeyboards._format_seconds_delay(val),
                    callback_data=f"{SalesKeyboards.PREFIX_AD}:delay_set:{account_id}:{val}",
                    style="success" if selected else None,
                ))
            builder.row(*row)
        random_text = (
            f"🎲 Случайно: {current_delay}-{current_delay_max} сек"
            if is_random
            else "🎲 Случайно"
        )
        is_custom = not is_random and current_delay not in presets
        custom_text = (
            f"✏️ Указать своё: {current_delay} сек"
            if is_custom
            else "✏️ Указать своё"
        )
        builder.row(
            InlineKeyboardButton(
                text=random_text,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=custom_text,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:delay_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def delay_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AD}:delay:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def toggle_setting_menu(account_id: int, title: str, description: str,
                            enabled: bool, toggle_callback: str,
                            back_callback: str, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        toggle_text = s.btn_disable if enabled else s.btn_enable
        builder.button(text=toggle_text, callback_data=toggle_callback)
        builder.button(text=s.btn_back, callback_data=back_callback)
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def delivery_log(
        account_id: int,
        page: int = 1,
        total_pages: int = 1,
        date_filter: str | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        date_buttons = [
            InlineKeyboardButton(
                text=f"📅 {date_filter}" if date_filter else "🔎 Фильтр по дате",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AD}:log_date_input:"
                    f"{account_id}:{page}"
                ),
            )
        ]
        if date_filter:
            date_buttons.append(
                InlineKeyboardButton(
                    text="❌ Сбросить дату",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AD}:log_date_reset:{account_id}"
                    ),
                )
            )
        builder.row(*date_buttons)
        builder.row(
            InlineKeyboardButton(
                text="◀️",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:log:{account_id}:{page - 1 if page > 1 else page}",
                style="primary" if page > 1 else None,
            ),
            InlineKeyboardButton(
                text=f"{page} / {total_pages}",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AD}:log_page_input:"
                    f"{account_id}:{total_pages}:{page}"
                ),
            ),
            InlineKeyboardButton(
                text="▶️",
                callback_data=f"{SalesKeyboards.PREFIX_AD}:log:{account_id}:{page + 1 if page < total_pages else page}",
                style="primary" if page < total_pages else None,
            ),
        )
        builder.row(InlineKeyboardButton(
            text="🗑 Очистить",
            callback_data=f"{SalesKeyboards.PREFIX_AD}:log_clear:{account_id}",
            style="danger",
        ))
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AD}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("review_replies")
    def reviews_menu(
        account_id: int,
        enabled: bool,
        delay: int,
        delay_random_min: int,
        delay_random_max: int,
        s=None,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Остановить" if enabled else "▶️ Запустить",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )

        builder.button(
            text="✏️ Изменить шаблон",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:edit_general:{account_id}",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{SalesKeyboards.PREFIX_RV}:reset_general:{account_id}",
                style="danger",
            )
        builder.button(
            text="⭐ Ответы по звёздам",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:stars:{account_id}",
        )

        if delay_random_min and delay_random_max:
            delay_text = f"{delay_random_min}-{delay_random_max} сек"
        else:
            delay_text = SalesKeyboards._format_delay(delay)
        builder.button(
            text=f"⏱️ Задержка: {delay_text}",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:delay:{account_id}",
        )
        builder.button(
            text="📜 Логи",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:log:{account_id}:1",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
        )
        builder.adjust(1, 2 if has_custom else 1, 1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_stars_menu(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        stars_labels = {n: f"⭐ {n}" for n in range(1, 6)}
        for star in [5, 4, 3, 2, 1]:
            builder.button(
                text=stars_labels[star],
                callback_data=f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:{account_id}",
        )
        builder.adjust(2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_general_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def star_templates(
        account_id: int,
        star: int,
        has_templates: bool = True,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="➕ Добавить",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:add_tpl:{account_id}:{star}",
        )
        if has_templates:
            builder.button(
                text="✏️ Редактировать",
                callback_data=f"{SalesKeyboards.PREFIX_RV}:edit_tpls:{account_id}:{star}",
            )
            builder.button(
                text="🗑 Удалить все",
                callback_data=f"{SalesKeyboards.PREFIX_RV}:del_all_tpls:{account_id}:{star}",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:stars:{account_id}",
        )
        builder.adjust(1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def add_template_cancel(account_id: int, star: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def change_template_cancel(
        account_id: int,
        template_id: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{SalesKeyboards.PREFIX_RV}:edit_tpl:"
                f"{account_id}:{template_id}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def edit_templates_list(
        account_id: int,
        star: int,
        templates: list,
        page: int = 1,
        total_pages: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for tpl in templates:
            short = tpl.template_text[:28] + "..." if len(tpl.template_text) > 28 else tpl.template_text
            builder.button(
                text=short,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:edit_tpl:{account_id}:{tpl.id}",
                style="success" if tpl.is_active else "danger",
            )
        builder.adjust(1)
        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_RV}:edit_tpls:"
                        f"{account_id}:{star}:1"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_RV}:edit_tpls:"
                        f"{account_id}:{star}:{max(1, page - 1)}"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text=f"{page}/{total_pages}",
                    callback_data="noop",
                ),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_RV}:edit_tpls:"
                        f"{account_id}:{star}:{min(total_pages, page + 1)}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_RV}:edit_tpls:"
                        f"{account_id}:{star}:{total_pages}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
            )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def edit_template_actions(account_id: int, template_id: int, star: int,
                              is_active: bool = True, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="⏸ Отключить" if is_active else "▶️ Включить",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:tpl_toggle:{account_id}:{template_id}",
            style="danger" if is_active else "success",
        )
        builder.button(
            text="✏️ Изменить текст",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:change_tpl:{account_id}:{template_id}",
        )
        builder.button(
            text="🗑 Удалить",
            callback_data=f"{SalesKeyboards.PREFIX_RV}:del_tpl:{account_id}:{template_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:edit_tpls:{account_id}:{star}",
        )
        builder.adjust(1, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def delete_template_confirm(
        account_id: int,
        template_id: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(
                text="🗑 Да, удалить",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_RV}:del_tpl_confirm:"
                    f"{account_id}:{template_id}"
                ),
                style="danger",
            ),
            InlineKeyboardButton(
                text=s.btn_cancel,
                callback_data=(
                    f"{SalesKeyboards.PREFIX_RV}:edit_tpl:"
                    f"{account_id}:{template_id}"
                ),
            ),
        )
        cancel_callback = (
            f"{SalesKeyboards.PREFIX_RV}:edit_tpl:"
            f"{account_id}:{template_id}"
        )
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def delete_all_templates_confirm(account_id: int, star: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(
                text="🗑 Да, удалить",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_RV}:del_all_confirm:"
                    f"{account_id}:{star}"
                ),
                style="danger",
            ),
            InlineKeyboardButton(
                text=s.btn_cancel,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}",
            ),
        )
        cancel_callback = f"{SalesKeyboards.PREFIX_RV}:star:{account_id}:{star}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def review_delay(
        account_id: int,
        current_delay: int = 0,
        current_delay_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [0, 5, 10, 15, 30, 60]
        is_random = bool(current_delay_max and current_delay_max > current_delay)
        for i in range(0, len(presets), 3):
            row = []
            for val in presets[i:i+3]:
                selected = not is_random and current_delay == val
                row.append(InlineKeyboardButton(
                    text=SalesKeyboards._format_seconds_delay(val),
                    callback_data=f"{SalesKeyboards.PREFIX_RV}:delay_set:{account_id}:{val}",
                    style="success" if selected else None,
                ))
            builder.row(*row)
        random_text = (
            f"🎲 Случайно: {current_delay}-{current_delay_max} сек"
            if is_random
            else "🎲 Случайно"
        )
        is_custom = not is_random and current_delay not in presets
        custom_text = (
            f"✏️ Указать своё: {current_delay} сек"
            if is_custom
            else "✏️ Указать своё"
        )
        builder.row(
            InlineKeyboardButton(
                text=random_text,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:delay_random:{account_id}",
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=custom_text,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:delay_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_RV}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def review_delay_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RV}:delay:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def _format_seconds_delay(seconds: int) -> str:
        return "Нет" if seconds == 0 else f"{seconds} сек"

    @staticmethod
    def _format_delay(seconds: int) -> str:
        if seconds == 0:
            return "Нет"
        if seconds < 60:
            return f"{seconds} сек"
        minutes = seconds // 60
        return f"{minutes} мин"

    @staticmethod
    def _format_minutes(minutes: int) -> str:
        if minutes < 60:
            return f"{minutes} мин"
        hours, remainder = divmod(minutes, 60)
        if remainder:
            return f"{hours} ч {remainder} мин"
        return f"{hours} ч"

    @staticmethod
    def _format_price(price: float) -> str:
        if price == int(price):
            return f"{int(price):,}".replace(",", " ")
        return f"{price:,.2f}".replace(",", " ")

    @staticmethod
    def active_orders_list(account_id: int, orders: list[dict], page: int = 1, total_pages: int = 1, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for order in orders:
            order_id = order.get("order_id", "")
            if not order_id:
                continue
            desc = order.get("description", "Заказ")
            price = order.get("price", 0)
            currency = order.get("currency", "₽")
            price_str = f" • {SalesKeyboards._format_price(price)} {currency}"
            max_desc_len = 35 - len(price_str)
            if len(desc) > max_desc_len:
                desc = desc[:max_desc_len - 1] + "…"
            builder.button(
                text=f"📦 {desc}{price_str}",
                callback_data=f"{SalesKeyboards.PREFIX_SALES}:order_detail:{account_id}:{order_id}:{page}",
            )

        builder.adjust(1)

        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:1",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:{max(1, page - 1)}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(text=f"{page}/{total_pages}",
                                     callback_data=f"{SalesKeyboards.PREFIX_SALES_ORDERS_PAGE_INPUT}:{account_id}:{total_pages}"),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:{min(total_pages, page + 1)}",
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:{total_pages}",
                    style="primary" if page < total_pages else None,
                ),
            )

        builder.row(
            InlineKeyboardButton(
                text="🔄 Обновить",
                callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:1",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def empty_list_back(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def order_detail_back(
        account_id: int,
        page: int = 1,
        order_id: str | None = None,
        order_url: str | None = None,
        can_refund: bool = False,
        s=None,
        back_callback: str | None = None,
        refund_callback: str | None = None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        if order_id:
            builder.row(
                InlineKeyboardButton(
                    text="📦 Заказ",
                    url=order_url or f"https://funpay.com/orders/{order_id}/",
                ),
                InlineKeyboardButton(
                    text="✏️ Написать",
                    callback_data=f"ntf_write:{account_id}:{order_id}",
                ),
            )
            builder.row(
                InlineKeyboardButton(
                    text="📋 Заготовки",
                    callback_data=f"ntf_templates:{account_id}:{order_id}",
                ),
                *(
                    [InlineKeyboardButton(
                        text="↩️ Возврат",
                        callback_data=refund_callback or (
                            f"{SalesKeyboards.PREFIX_SALES}:order_refund:{account_id}:{order_id}:{page}"
                        ),
                        style="danger",
                    )]
                    if can_refund else []
                ),
            )
            builder.row(InlineKeyboardButton(
                text="📜 История",
                callback_data=f"ntf_history:{order_id}",
            ))
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=back_callback or (
                    f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:{page}"
                ),
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def order_refund_confirm(
        account_id: int,
        order_id: str,
        page: int = 1,
        s=None,
        confirm: str | None = None,
        cancel: str | None = None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        from telegram.refund_confirm import refund_confirm_row

        builder = InlineKeyboardBuilder()
        builder.row(*refund_confirm_row(
            confirm or f"{SalesKeyboards.PREFIX_SALES}:order_refund_confirm:{account_id}:{order_id}:{page}",
            cancel or f"{SalesKeyboards.PREFIX_SALES}:order_detail:{account_id}:{order_id}:{page}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def orders_page_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:orders:{account_id}:1",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    @with_instruction("order_reminders")
    def reminder_menu(account_id: int, enabled: bool, delay: int, has_template: bool, pending_count: int = 0, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Остановить" if enabled else "▶️ Запустить",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )

        if delay == 0:
            delay_text = "Нет"
        elif delay >= 60:
            hours = delay // 60
            minutes = delay % 60
            if minutes > 0:
                delay_text = f"{hours} ч {minutes} мин"
            else:
                delay_text = f"{hours} ч"
        else:
            delay_text = f"{delay} мин"

        builder.button(
            text=f"⏱ Перерыв: {delay_text}",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:delay:{account_id}",
        )

        builder.button(
            text=s.rm_template_btn,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:template:{account_id}",
        )

        builder.button(
            text="📨 Ручная отправка",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:manual:{account_id}",
        )
        builder.button(
            text="📜 Логи",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:log:{account_id}:1",
        )

        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
        )
        builder.adjust(1, 2, 2, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_delay_select(
        account_id: int,
        current_delay: int = 0,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [
            (0, "Нет"),
            (60, "1 час"),
            (120, "2 часа"),
            (180, "3 часа"),
            (240, "4 часа"),
            (360, "6 часов"),
            (720, "12 часов"),
            (1440, "24 часа"),
        ]
        preset_values = {value for value, _ in presets}
        for i in range(0, len(presets), 3):
            row = []
            for val, label in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=label,
                    callback_data=f"{SalesKeyboards.PREFIX_RM}:delay_set:{account_id}:{val}",
                    style="success" if current_delay == val else None,
                ))
            builder.row(*row)
        is_custom = current_delay not in preset_values
        custom_text = (
            f"✏️ Указать своё: {SalesKeyboards._format_minutes(current_delay)}"
            if is_custom
            else "✏️ Указать своё"
        )
        builder.row(
            InlineKeyboardButton(
                text=custom_text,
                callback_data=f"{SalesKeyboards.PREFIX_RM}:delay_custom:{account_id}",
                style="success" if is_custom else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_RM}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_delay_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:delay:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_template_menu(account_id: int, has_custom: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="✏️ Изменить шаблон",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:edit_template:{account_id}",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{SalesKeyboards.PREFIX_RM}:clear_template:{account_id}",
                style="danger",
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_template_delete_confirm(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text="↩️ Да, вернуть",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:clear_template:{account_id}",
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:template:{account_id}",
        )
        builder.adjust(2)
        cancel_callback = f"{SalesKeyboards.PREFIX_RM}:template:{account_id}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def reminder_template_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:template:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_manual_menu(account_id: int, pending_count: int, min_age: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        if pending_count > 0:
            builder.button(
                text="📤 Отправить всем",
                callback_data=f"{SalesKeyboards.PREFIX_RM}:send_all:{account_id}",
            )
            builder.button(
                text="✏️ Написать своё сообщение",
                callback_data=f"{SalesKeyboards.PREFIX_RM}:send_custom:{account_id}",
            )

        if min_age >= 60:
            hours = min_age // 60
            minutes = min_age % 60
            if minutes > 0:
                min_age_text = f"{hours} ч {minutes} мин"
            else:
                min_age_text = f"{hours} ч"
        else:
            min_age_text = f"{min_age} мин"

        builder.button(
            text=s.rm_min_age_btn.format(age=min_age_text),
            callback_data=f"{SalesKeyboards.PREFIX_RM}:min_age:{account_id}",
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_min_age_select(
        account_id: int,
        current_min_age: int = 60,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [
            (60, "1 час"),
            (120, "2 часа"),
            (180, "3 часа"),
            (240, "4 часа"),
            (360, "6 часов"),
            (720, "12 часов"),
            (1440, "24 часа"),
        ]
        preset_values = {value for value, _ in presets}
        for i in range(0, 6, 3):
            row = []
            for val, label in presets[i:i+3]:
                row.append(InlineKeyboardButton(
                    text=label,
                    callback_data=f"{SalesKeyboards.PREFIX_RM}:min_age_set:{account_id}:{val}",
                    style="success" if current_min_age == val else None,
                ))
            builder.row(*row)
        is_custom = current_min_age not in preset_values
        custom_text = (
            f"✏️ Указать своё: {SalesKeyboards._format_minutes(current_min_age)}"
            if is_custom
            else "✏️ Указать своё"
        )
        builder.row(
            InlineKeyboardButton(
                text="24 часа",
                callback_data=f"{SalesKeyboards.PREFIX_RM}:min_age_set:{account_id}:1440",
                style="success" if current_min_age == 1440 else None,
            ),
            InlineKeyboardButton(
                text=custom_text,
                callback_data=f"{SalesKeyboards.PREFIX_RM}:min_age_custom:{account_id}",
                style="success" if is_custom else None,
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_RM}:manual:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_min_age_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:min_age:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_send_confirm(account_id: int, count: int, is_custom: bool = False, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        confirm_cb = f"{SalesKeyboards.PREFIX_RM}:send_custom_confirm:{account_id}" if is_custom else f"{SalesKeyboards.PREFIX_RM}:send_all_confirm:{account_id}"
        builder.button(
            text=f"✅ Да, отправить ({count})",
            callback_data=confirm_cb,
        )
        builder.button(
            text="❌ Отмена",
            callback_data=f"{SalesKeyboards.PREFIX_RM}:manual:{account_id}",
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_manual_back(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back, callback_data=f"{SalesKeyboards.PREFIX_RM}:manual:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def reminder_custom_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_RM}:manual:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def _af_stars_word(stars: int, s) -> str:
        if stars == 1:
            return s.af_stars_word_1
        elif stars in (2, 3, 4):
            return s.af_stars_word_2
        return s.af_stars_word_5

    @staticmethod
    def _af_format_delay(delay: int, s) -> str:
        if delay == 0:
            return "Нет"
        return f"{delay} сек"

    @staticmethod
    def _af_format_amount(amount: float, s) -> str:
        if amount <= 0:
            return s.af_max_amount_no_limit
        if amount == int(amount):
            return f"{int(amount)} ₽"
        return f"{amount:.2f} ₽"

    @staticmethod
    @with_instruction("auto_refund")
    def auto_refund_menu(account_id: int, enabled: bool, stars_threshold: int,
                         delay: int, max_amount: float, delete_review: bool,
                         message_enabled: bool,
                         delay_max: int | None = None,
                         s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Остановить" if enabled else "▶️ Запустить",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )

        builder.button(
            text=f"⭐ Порог: ≤ {stars_threshold}",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:stars:{account_id}",
        )

        if delay_max and delay_max > delay:
            delay_text = (
                f"{SalesKeyboards._af_format_delay(delay, s)}–"
                f"{SalesKeyboards._af_format_delay(delay_max, s)}"
            )
        else:
            delay_text = SalesKeyboards._af_format_delay(delay, s)
        builder.button(
            text=s.af_delay_btn.format(delay=delay_text),
            callback_data=f"{SalesKeyboards.PREFIX_AF}:delay:{account_id}",
        )

        amount_text = SalesKeyboards._af_format_amount(max_amount, s)
        builder.button(
            text=f"💰 Максимальная сумма: {amount_text}",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:max_amount:{account_id}",
        )

        builder.button(
            text="🗑 Удалять отзыв",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:delete_review:{account_id}",
            style="success" if delete_review else "danger",
        )

        builder.button(
            text="📜 Логи",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:log:{account_id}",
        )

        builder.button(
            text=s.af_message_btn,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:message:{account_id}",
        )

        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_SALES}:{account_id}",
        )
        builder.adjust(1, 2, 1, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_stars_select(account_id: int, current: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        options = [
            (1, s.af_stars_1_text),
            (2, s.af_stars_2_text),
            (3, s.af_stars_3_text),
            (4, s.af_stars_4_text),
        ]
        for val, text in options:
            builder.button(
                text=s.af_stars_option.format(stars=val, text=text),
                callback_data=f"{SalesKeyboards.PREFIX_AF}:stars_set:{account_id}:{val}",
                style="success" if val == current else None,
            )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
        )
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_delay(
        account_id: int,
        current_delay: int = 0,
        current_delay_max: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        presets = [
            (0, "Нет"),
            (10, "10 сек"),
            (30, "30 сек"),
            (60, "1 мин"),
            (180, "3 мин"),
            (300, "5 мин"),
        ]
        preset_values = {value for value, _ in presets}
        is_random = bool(
            current_delay_max and current_delay_max > current_delay
        )
        for index in range(0, len(presets), 3):
            builder.row(*[
                InlineKeyboardButton(
                    text=label,
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AF}:delay_set:"
                        f"{account_id}:{value}"
                    ),
                    style=(
                        "success"
                        if not is_random and current_delay == value
                        else None
                    ),
                )
                for value, label in presets[index:index + 3]
            ])
        random_text = (
            "🎲 Случайно: "
            f"{SalesKeyboards._format_delay(current_delay)}–"
            f"{SalesKeyboards._format_delay(current_delay_max)}"
            if is_random
            else "🎲 Случайно"
        )
        is_custom = not is_random and current_delay not in preset_values
        custom_text = (
            f"✏️ Указать своё: {SalesKeyboards._format_delay(current_delay)}"
            if is_custom
            else "✏️ Указать своё"
        )
        builder.row(
            InlineKeyboardButton(
                text=random_text,
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:delay_random:{account_id}"
                ),
                style="success" if is_random else None,
            ),
            InlineKeyboardButton(
                text=custom_text,
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:delay_custom:{account_id}"
                ),
                style="success" if is_custom else None,
            ),
        )
        builder.row(InlineKeyboardButton(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_delay_input(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:delay:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_max_amount(
        account_id: int,
        current_amount: float = 0,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        amount_value = float(current_amount or 0)
        presets = [
            (0, "Без лимита"),
            (10, "10 ₽"),
            (50, "50 ₽"),
            (100, "100 ₽"),
        ]
        preset_values = {float(value) for value, _ in presets}
        for value, label in presets:
            builder.button(
                text=label,
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:max_amount_set:"
                    f"{account_id}:{value}"
                ),
                style="success" if amount_value == value else None,
            )
        is_custom = amount_value not in preset_values
        builder.button(
            text=(
                "✏️ Указать своё: "
                f"{SalesKeyboards._af_format_amount(amount_value, s)}"
                if is_custom
                else "✏️ Указать своё"
            ),
            callback_data=(
                f"{SalesKeyboards.PREFIX_AF}:max_amount_custom:{account_id}"
            ),
            style="success" if is_custom else None,
        )
        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
        )
        builder.adjust(2, 2, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_max_amount_input(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:max_amount:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_message_menu(
        account_id: int,
        msg_enabled: bool,
        has_template: bool,
        s=None,
        has_custom: bool = False,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()

        builder.button(
            text="⏸ Отключить" if msg_enabled else "▶️ Включить",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:message_toggle:{account_id}",
            style="danger" if msg_enabled else "success",
        )

        builder.button(
            text=(
                "✏️ Редактировать"
                if has_template
                else "➕ Добавить"
            ),
            callback_data=f"{SalesKeyboards.PREFIX_AF}:message_edit:{account_id}",
        )
        if has_custom:
            builder.button(
                text="↩️ Сбросить",
                callback_data=f"{SalesKeyboards.PREFIX_AF}:message_clear:{account_id}",
                style="danger",
            )

        builder.button(
            text=s.btn_back,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
        )
        if has_custom:
            builder.adjust(1, 2, 1)
        else:
            builder.adjust(1, 1, 1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_message_clear_confirm(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(
                text="🗑 Да, удалить",
                callback_data=f"{SalesKeyboards.PREFIX_AF}:message_clear:{account_id}",
                style="danger",
            ),
            InlineKeyboardButton(
                text=s.btn_cancel,
                callback_data=f"{SalesKeyboards.PREFIX_AF}:message:{account_id}",
            ),
        )
        cancel_callback = f"{SalesKeyboards.PREFIX_AF}:message:{account_id}"
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            cancel_callback,
        )

    @staticmethod
    def auto_refund_log(
        account_id: int,
        page: int,
        total_pages: int,
        date_filter: str | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        date_buttons = [
            InlineKeyboardButton(
                text=f"📅 {date_filter}" if date_filter else "🔎 Фильтр по дате",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:log_date_input:"
                    f"{account_id}:{page}"
                ),
            )
        ]
        if date_filter:
            date_buttons.append(
                InlineKeyboardButton(
                    text="❌ Сбросить дату",
                    callback_data=(
                        f"{SalesKeyboards.PREFIX_AF}:log_date_reset:{account_id}"
                    ),
                )
            )
        builder.row(*date_buttons)
        builder.row(
            InlineKeyboardButton(
                text="◀️",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:log:{account_id}:{page - 1}"
                    if page > 1
                    else "noop"
                ),
                style="primary" if page > 1 else None,
            ),
            InlineKeyboardButton(
                text=f"{page} / {total_pages}",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:log_page_input:"
                    f"{account_id}:{total_pages}:{page}"
                ),
            ),
            InlineKeyboardButton(
                text="▶️",
                callback_data=(
                    f"{SalesKeyboards.PREFIX_AF}:log:{account_id}:{page + 1}"
                    if page < total_pages
                    else "noop"
                ),
                style="primary" if page < total_pages else None,
            ),
        )
        builder.row(InlineKeyboardButton(
            text="🗑 Очистить",
            callback_data=f"{SalesKeyboards.PREFIX_AF}:log_clear:{account_id}",
            style="danger",
        ))
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{SalesKeyboards.PREFIX_AF}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def feature_log(
        prefix: str,
        account_id: int,
        page: int,
        total_pages: int,
        back_callback: str,
        date_filter: str | None = None,
        stars_filter: int | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        date_button = InlineKeyboardButton(
            text=f"📅 {date_filter}" if date_filter else "🔎 Фильтр по дате",
            callback_data=f"{prefix}:log_date_input:{account_id}:{page}",
        )
        if date_filter:
            builder.row(
                date_button,
                InlineKeyboardButton(
                    text="❌ Сбросить дату",
                    callback_data=f"{prefix}:log_date_reset:{account_id}",
                )
            )
        elif prefix == SalesKeyboards.PREFIX_RV:
            builder.row(
                date_button,
                InlineKeyboardButton(
                    text=(
                        f"⭐ Оценка: {stars_filter}"
                        if stars_filter
                        else "⭐ Все оценки"
                    ),
                    callback_data=f"{prefix}:log_stars:{account_id}:{page}",
                ),
            )
        else:
            builder.row(date_button)
        if date_filter and prefix == SalesKeyboards.PREFIX_RV:
            builder.row(
                InlineKeyboardButton(
                    text=(
                        f"⭐ Оценка: {stars_filter}"
                        if stars_filter
                        else "⭐ Все оценки"
                    ),
                    callback_data=f"{prefix}:log_stars:{account_id}:{page}",
                )
            )
        builder.row(
            InlineKeyboardButton(
                text="◀️",
                callback_data=(
                    f"{prefix}:log:{account_id}:{page - 1}"
                    if page > 1
                    else "noop"
                ),
                style="primary" if page > 1 else None,
            ),
            InlineKeyboardButton(
                text=f"{page} / {total_pages}",
                callback_data=(
                    f"{prefix}:log_page_input:"
                    f"{account_id}:{total_pages}:{page}"
                ),
            ),
            InlineKeyboardButton(
                text="▶️",
                callback_data=(
                    f"{prefix}:log:{account_id}:{page + 1}"
                    if page < total_pages
                    else "noop"
                ),
                style="primary" if page < total_pages else None,
            ),
        )
        builder.row(InlineKeyboardButton(
            text="🗑 Очистить",
            callback_data=f"{prefix}:log_clear:{account_id}",
            style="danger",
        ))
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=back_callback,
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def log_page_input_cancel(
        prefix: str,
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{prefix}:log:{account_id}:{current_page}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def log_date_input_cancel(
        prefix: str,
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{prefix}:log:{account_id}:{current_page}",
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def auto_refund_cancel_input(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=f"{SalesKeyboards.PREFIX_AF}:message:{account_id}",
        )
        return finalize_settings_markup(builder.as_markup())
