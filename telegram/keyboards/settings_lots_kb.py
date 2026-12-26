from telegram.keyboards.ui import finalize_settings_markup

from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telegram.locales import ru as _ru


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


class LotsKeyboards:
    PREFIX_LP = "set_lp"
    PREFIX_RAISE = "set_raise"
    PREFIX_LOTS = "set_lots"

    @staticmethod
    def lots_menu(account_id: int, raise_enabled: bool, lots_count: int = 0, s=None,
                  can_publish: bool = True) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        r_s = s.btn_enabled_status if raise_enabled else s.btn_disabled_status
        lots_text = s.lots_my_lots_count.format(count=lots_count) if lots_count > 0 else s.lots_my_lots
        builder.button(text=s.lots_auto_raise.format(status=r_s),
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:{account_id}")
        builder.button(text=lots_text,
                       callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:1")
        if can_publish:
            builder.button(text="➕ Выставить лот", callback_data=f"set_pub:{account_id}")
        builder.button(text=s.btn_back, callback_data=f"set:menu:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_menu(account_id: int, enabled: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.lots_raise_disable if enabled else s.lots_raise_start,
            callback_data=f"{LotsKeyboards.PREFIX_RAISE}:toggle:{account_id}",
            style="danger" if enabled else "success",
        )
        builder.button(text=s.lots_raise_log,
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{LotsKeyboards.PREFIX_LP}:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_lot_search(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back,
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:{account_id}")
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_lot_found(account_id: int, lot_id: int, lot_name: str,
                        enabled: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        status = s.btn_enabled_status if enabled else s.btn_disabled_status
        builder.button(
            text=f"📦 {lot_name}\n     Автоподнятие: {status}",
            callback_data=f"{LotsKeyboards.PREFIX_RAISE}:lot:{account_id}:{lot_id}",
        )
        builder.button(text=s.btn_back,
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:lots:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_lot_detail(account_id: int, lot_id: int, enabled: bool, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        toggle = s.btn_disable if enabled else s.btn_enable
        builder.button(text=toggle,
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:lot_toggle:{account_id}:{lot_id}")
        builder.button(text=s.btn_back,
                       callback_data=f"{LotsKeyboards.PREFIX_RAISE}:lots:{account_id}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_log(
        account_id: int,
        page: int = 1,
        total_pages: int = 1,
        date_filter: str | None = None,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(
                text=f"📅 {date_filter}" if date_filter else "🔎 Фильтр по дате",
                callback_data=(
                    f"{LotsKeyboards.PREFIX_RAISE}:log_date_input:"
                    f"{account_id}:{page}"
                ),
            )
        )
        if date_filter:
            builder.row(
                InlineKeyboardButton(
                    text="❌ Сбросить дату",
                    callback_data=(
                        f"{LotsKeyboards.PREFIX_RAISE}:log_date_reset:{account_id}"
                    ),
                )
            )
        builder.row(
            InlineKeyboardButton(
                text="◀️",
                callback_data=(
                    f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:{page - 1}"
                    if page > 1
                    else "noop"
                ),
                style="primary" if page > 1 else None,
            ),
            InlineKeyboardButton(
                text=f"{page} / {total_pages}",
                callback_data=(
                    f"{LotsKeyboards.PREFIX_RAISE}:log_page_input:"
                    f"{account_id}:{total_pages}:{page}"
                ),
            ),
            InlineKeyboardButton(
                text="▶️",
                callback_data=(
                    f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:{page + 1}"
                    if page < total_pages
                    else "noop"
                ),
                style="primary" if page < total_pages else None,
            ),
        )
        builder.row(
            InlineKeyboardButton(
                text="🗑 Очистить",
                callback_data=f"{LotsKeyboards.PREFIX_RAISE}:log_clear:{account_id}",
                style="danger",
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{LotsKeyboards.PREFIX_RAISE}:{account_id}",
            )
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_log_page_input_cancel(
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:{current_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def raise_log_date_input_cancel(
        account_id: int,
        current_page: int,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{LotsKeyboards.PREFIX_RAISE}:log:{account_id}:{current_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def my_lots(account_id: int, lots: list, page: int,
                total_pages: int, s=None, bulk: dict | None = None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        for lot in lots:
            lot_id = lot.get("lot_id", 0)
            name = lot.get("description") or lot.get("name") or "—"
            raw_price = lot.get("price", 0)
            currency = lot.get("currency", "₽")
            if raw_price:
                price = f"{round(raw_price, 2):g} {currency}"
            else:
                price = "—"
            builder.button(
                text=f"📦 {name[:40]} • {price}",
                callback_data=f"{LotsKeyboards.PREFIX_LOTS}:lot:{account_id}:{lot_id}:{page}",
                style="primary" if lot.get("active", True) else "danger",
            )
        builder.adjust(1)

        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:1",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{max(1, page - 1)}",
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(text=f"{page}/{total_pages}",
                                     callback_data=f"{LotsKeyboards.PREFIX_LOTS}:page_input:{account_id}:{total_pages}"),
                InlineKeyboardButton(
                    text="▶️",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{min(total_pages, page + 1)}",
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{total_pages}",
                    style="primary" if page < total_pages else None,
                ),
            )

        search_callback = (
            f"{LotsKeyboards.PREFIX_LOTS}:search:{account_id}:{page}"
        )
        builder.row(
            InlineKeyboardButton(
                text="🔍 Поиск",
                callback_data=search_callback,
                style=None,
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_refresh,
                callback_data=f"{LotsKeyboards.PREFIX_LOTS}:refresh:{account_id}",
            )
        )
        if bulk and int(bulk.get("total") or 0) > 0:
            if bulk.get("all_inactive"):
                builder.row(InlineKeyboardButton(
                    text="👁 Активировать все лоты",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:bulk:{account_id}:on",
                    style="success",
                ))
            else:
                builder.row(InlineKeyboardButton(
                    text="🙈 Деактивировать все лоты",
                    callback_data=f"{LotsKeyboards.PREFIX_LOTS}:bulk:{account_id}:off",
                    style="danger",
                ))
            builder.row(InlineKeyboardButton(
                text="🗑 Удалить все лоты",
                callback_data=f"{LotsKeyboards.PREFIX_LOTS}:bulk:{account_id}:del",
                style="danger",
            ))

        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=f"{LotsKeyboards.PREFIX_LP}:{account_id}",
            )
        )
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            search_callback,
        )

    @staticmethod
    def lots_list_callback(account_id: int, page: int) -> str:
        if page < 0:
            return f"{LotsKeyboards.PREFIX_LOTS}:search_page:{account_id}:{abs(page)}"
        return f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{page}"

    @staticmethod
    def lot_delete_confirm(account_id: int, lot_id: int, page: int) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.button(text="🗑 Да, удалить навсегда",
                       callback_data=f"{LotsKeyboards.PREFIX_LOTS}:delok:{account_id}:{lot_id}:{page}",
                       style="danger")
        builder.button(text="‹ Назад", callback_data=f"{LotsKeyboards.PREFIX_LOTS}:lot:{account_id}:{lot_id}:{page}")
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def bulk_confirm(account_id: int, action: str) -> InlineKeyboardMarkup:
        texts = {
            "off": ("🙈 Да, деактивировать все", "danger"),
            "on": ("👁 Да, активировать все", "success"),
            "del": ("🗑 Да, удалить все навсегда", "danger"),
        }
        text, style = texts[action]
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text=text,
            callback_data=f"{LotsKeyboards.PREFIX_LOTS}:bulkok:{account_id}:{action}",
            style=style,
        ))
        builder.row(InlineKeyboardButton(
            text="‹ Назад", callback_data=LotsKeyboards.lots_list_callback(account_id, 1),
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def bulk_stop(account_id: int) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(
            text="⏹ Остановить",
            callback_data=f"{LotsKeyboards.PREFIX_LOTS}:bulkstop:{account_id}",
            style="danger",
        ))
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_deleted(account_id: int, page: int) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.button(text="‹ Назад", callback_data=LotsKeyboards.lots_list_callback(account_id, page))
        builder.adjust(1)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_detail(account_id: int, lot_id: int, is_active: bool, page: int = 1, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        deact_text = s.lots_deactivate_btn if is_active else s.lots_activate_btn
        target_active = 0 if is_active else 1
        builder.button(
            text=deact_text,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:deact:"
                f"{account_id}:{lot_id}:{page}:{target_active}"
            ),
            style="danger" if is_active else "success",
        )
        builder.button(
            text=s.lots_change_price_btn,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:price:"
                f"{account_id}:{lot_id}:{page}"
            ),
        )
        builder.button(
            text=s.lots_setup_delivery_btn,
            callback_data=f"set_ad:lot:{account_id}:{lot_id}:from_lots:{page}",
        )
        builder.button(
            text=s.lots_statistics_btn,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:stats:"
                f"{account_id}:{lot_id}:{page}"
            ),
        )
        builder.button(
            text=getattr(s, "lots_delete_btn", _ru.lots_delete_btn),
            callback_data=f"{LotsKeyboards.PREFIX_LOTS}:del:{account_id}:{lot_id}:{page}",
            style="danger",
        )
        back_callback = LotsKeyboards.lots_list_callback(account_id, page)
        builder.button(text=s.btn_back, callback_data=back_callback)
        builder.adjust(1)
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            back_callback,
        )

    @staticmethod
    def lot_search_results(
        account_id: int,
        lots: list,
        page: int,
        total_pages: int,
        source_page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        detail_page = -max(1, page)
        for lot in lots:
            lot_id = lot.get("lot_id", 0)
            name = lot.get("description") or lot.get("name") or "—"
            raw_price = lot.get("price", 0)
            currency = lot.get("currency", "₽")
            price = f"{round(raw_price, 2):g} {currency}" if raw_price else "—"
            builder.button(
                text=f"📦 {name[:40]} • {price}",
                callback_data=(
                    f"{LotsKeyboards.PREFIX_LOTS}:lot:"
                    f"{account_id}:{lot_id}:{detail_page}"
                ),
                style=None if lot.get("active", True) else "danger",
            )
        builder.adjust(1)

        if total_pages > 1:
            builder.row(
                InlineKeyboardButton(
                    text="≪",
                    callback_data=(
                        f"{LotsKeyboards.PREFIX_LOTS}:search_page:{account_id}:1"
                    ),
                    style="primary" if page > 1 else None,
                ),
                InlineKeyboardButton(
                    text="◀️",
                    callback_data=(
                        f"{LotsKeyboards.PREFIX_LOTS}:search_page:"
                        f"{account_id}:{max(1, page - 1)}"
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
                        f"{LotsKeyboards.PREFIX_LOTS}:search_page:"
                        f"{account_id}:{min(total_pages, page + 1)}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
                InlineKeyboardButton(
                    text="≫",
                    callback_data=(
                        f"{LotsKeyboards.PREFIX_LOTS}:search_page:"
                        f"{account_id}:{total_pages}"
                    ),
                    style="primary" if page < total_pages else None,
                ),
            )

        search_callback = (
            f"{LotsKeyboards.PREFIX_LOTS}:search:"
            f"{account_id}:{source_page}"
        )
        builder.row(
            InlineKeyboardButton(
                text="🔍 Новый поиск",
                callback_data=search_callback,
                style=None,
            )
        )
        builder.row(
            InlineKeyboardButton(
                text=s.btn_back,
                callback_data=(
                    f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{source_page}"
                ),
            )
        )
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            search_callback,
        )

    @staticmethod
    def lot_search_input_cancel(
        account_id: int,
        source_page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:{source_page}"
            ),
        )
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def lot_statistics(
        account_id: int,
        lot_id: int,
        page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        back_callback = (
            f"{LotsKeyboards.PREFIX_LOTS}:lot:{account_id}:{lot_id}:{page}"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back, callback_data=back_callback)
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            back_callback,
        )

    @staticmethod
    def price_input_cancel(
        account_id: int,
        lot_id: int,
        page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        back_callback = (
            f"{LotsKeyboards.PREFIX_LOTS}:lot:{account_id}:{lot_id}:{page}"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel, callback_data=back_callback)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def price_confirm(
        account_id: int,
        lot_id: int,
        page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(
            text=s.btn_confirm,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:price_ok:"
                f"{account_id}:{lot_id}:{page}"
            ),
        )
        builder.button(
            text=s.btn_cancel,
            callback_data=(
                f"{LotsKeyboards.PREFIX_LOTS}:lot:"
                f"{account_id}:{lot_id}:{page}"
            ),
        )
        builder.adjust(2)
        return finalize_settings_markup(builder.as_markup())

    @staticmethod
    def price_result(
        account_id: int,
        lot_id: int,
        page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        back_callback = (
            f"{LotsKeyboards.PREFIX_LOTS}:lot:{account_id}:{lot_id}:{page}"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_back, callback_data=back_callback)
        return _gray_callback(
            finalize_settings_markup(builder.as_markup()),
            back_callback,
        )

    @staticmethod
    def page_input_cancel(account_id: int, s=None) -> InlineKeyboardMarkup:
        if s is None: s = _ru
        builder = InlineKeyboardBuilder()
        builder.button(text=s.btn_cancel,
                       callback_data=f"{LotsKeyboards.PREFIX_LOTS}:{account_id}:1")
        return finalize_settings_markup(builder.as_markup())
