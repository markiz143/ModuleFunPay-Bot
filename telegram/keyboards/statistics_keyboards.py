from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import AccountStatus, FunPayAccount
from telegram.keyboards.inline import AccountKeyboards
from telegram.keyboards.ui import account_unavailable_keyboard, styled_button
from telegram.locales import ru as _ru


class StatisticsKeyboards:
    PREFIX = "stat"
    ACCOUNT = "stat_acc"
    REFRESH = "stat_refresh"
    ACTIVE_ORDERS = "stat_orders"
    LIST_PAGE_INPUT = "stat_page_input"
    ACTIVE_ORDERS_PAGE_INPUT = LIST_PAGE_INPUT
    RECENT_SALES = "stat_sales"
    RECENT_REFUNDS = "stat_refunds"
    LOT_STATS = "stat_lots"
    LOT_DETAIL = "stat_lot_detail"
    LOT_SORT = "stat_lot_sort"
    ORDER_DETAIL = "stat_order_detail"
    SALE_DETAIL = "stat_sale_detail"
    REFUND_DETAIL = "stat_refund_detail"
    COMBINED = "stat_combined"
    BACK_ACCOUNT = "stat_back_acc"
    BACK_LIST = "stat_back_list"
    BACK_ORDERS = "stat_back_orders"
    BACK_SALES = "stat_back_sales"
    BACK_REFUNDS = "stat_back_refunds"
    BACK_LOTS = "stat_back_lots"
    GO_ACCOUNTS = "stat_go_accounts"
    RETRY = "stat_retry"
    MAIN_MENU = "stat_main_menu"
    NOOP = "stat_noop"
    COMBINED_REFRESH = "stat_combined_refr"

    @staticmethod
    def account_select(accounts: list[FunPayAccount], s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for acc in accounts:
            style = (
                "success" if acc.status == AccountStatus.ACTIVE
                else "danger" if acc.status == AccountStatus.ERROR
                else "primary"
            )
            builder.row(styled_button(
                text=acc.username,
                callback_data=f"{StatisticsKeyboards.ACCOUNT}:{acc.id}",
                style=style,
            ))
        builder.row(styled_button(
            text="📊 Общая статистика",
            callback_data=StatisticsKeyboards.COMBINED,
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=StatisticsKeyboards.MAIN_MENU,
        ))
        return builder.as_markup()

    @staticmethod
    def no_accounts(s=None) -> InlineKeyboardMarkup:
        return AccountKeyboards.accounts_list([], s=s or _ru)

    @staticmethod
    def account_stats(account_id: int, active_orders_count: int = 0, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=f"{StatisticsKeyboards.REFRESH}:{account_id}",
            style="primary",
        ))
        builder.row(
            styled_button(
                text=f"📦 Активные заказы ({max(0, int(active_orders_count or 0))})",
                callback_data=f"{StatisticsKeyboards.ACTIVE_ORDERS}:{account_id}",
                style="primary",
            ),
            styled_button(
                text="🏷 Статистика лотов",
                callback_data=f"{StatisticsKeyboards.LOT_STATS}:{account_id}",
                style="primary",
            ),
        )
        builder.row(
            styled_button(
                text="↩️ Возвраты",
                callback_data=f"{StatisticsKeyboards.RECENT_REFUNDS}:{account_id}",
                style="danger",
            ),
            styled_button(
                text="✅ Продажи",
                callback_data=f"{StatisticsKeyboards.RECENT_SALES}:{account_id}",
                style="success",
            ),
        )
        return builder.as_markup()

    @staticmethod
    def account_error(account_id: int, s=None) -> InlineKeyboardMarkup:
        return account_unavailable_keyboard(
            account_id,
            f"{StatisticsKeyboards.RETRY}:{account_id}",
        )

    @staticmethod
    def active_orders(account_id: int, orders: list[dict], page: int = 1, total_pages: int = 1, s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for order in orders:
            order_id = order.get("order_id", "")
            if not order_id:
                continue
            desc = order.get("description", "Заказ")
            price = order.get("price", 0)
            currency = order.get("currency", "₽")
            price_str = f" • {StatisticsKeyboards._format_price(price)} {currency}"
            max_desc_len = 35 - len(price_str)
            if len(desc) > max_desc_len:
                desc = desc[:max_desc_len - 1] + "…"
            builder.row(styled_button(
                text=f"{desc}{price_str}",
                callback_data=f"{StatisticsKeyboards.ORDER_DETAIL}:{account_id}:{order_id}:{page}",
                style="primary",
            ))

        StatisticsKeyboards._add_pagination(
            builder,
            account_id,
            "orders",
            StatisticsKeyboards.ACTIVE_ORDERS,
            page,
            total_pages,
        )

        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=f"{StatisticsKeyboards.ACTIVE_ORDERS}:{account_id}",
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_ACCOUNT}:{account_id}",
        ))
        return builder.as_markup()

    @staticmethod
    def recent_sales(
        account_id: int,
        sales: list[dict],
        page: int = 1,
        total_pages: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for sale in sales:
            order_id = sale.get("order_id", "")
            if not order_id:
                continue
            desc = sale.get("description", "Продажа")
            price = sale.get("price", 0)
            currency = sale.get("currency", "₽")
            price_str = f" • {StatisticsKeyboards._format_price(price)} {currency}"
            max_desc_len = 35 - len(price_str)
            if len(desc) > max_desc_len:
                desc = desc[:max_desc_len - 1] + "…"
            builder.row(styled_button(
                text=f"{desc}{price_str}",
                callback_data=f"{StatisticsKeyboards.SALE_DETAIL}:{account_id}:{order_id}:{page}",
                style="success",
            ))
        StatisticsKeyboards._add_pagination(
            builder,
            account_id,
            "sales",
            StatisticsKeyboards.RECENT_SALES,
            page,
            total_pages,
        )
        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=f"{StatisticsKeyboards.RECENT_SALES}:{account_id}",
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_ACCOUNT}:{account_id}",
        ))
        return builder.as_markup()

    @staticmethod
    def recent_refunds(
        account_id: int,
        refunds: list[dict],
        page: int = 1,
        total_pages: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for refund in refunds:
            order_id = refund.get("order_id", "")
            if not order_id:
                continue
            desc = refund.get("description", "Возврат")
            price = refund.get("price", 0)
            currency = refund.get("currency", "₽")
            price_str = f" • {StatisticsKeyboards._format_price(price)} {currency}"
            max_desc_len = 35 - len(price_str)
            if len(desc) > max_desc_len:
                desc = desc[:max_desc_len - 1] + "…"
            builder.row(styled_button(
                text=f"{desc}{price_str}",
                callback_data=f"{StatisticsKeyboards.REFUND_DETAIL}:{account_id}:{order_id}:{page}",
                style="danger",
            ))
        StatisticsKeyboards._add_pagination(
            builder,
            account_id,
            "refunds",
            StatisticsKeyboards.RECENT_REFUNDS,
            page,
            total_pages,
        )
        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=f"{StatisticsKeyboards.RECENT_REFUNDS}:{account_id}",
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_ACCOUNT}:{account_id}",
        ))
        return builder.as_markup()

    @staticmethod
    def lot_stats(
        account_id: int,
        lots: list[dict],
        sort_by: str = "sales",
        page: int = 1,
        total_pages: int = 1,
        start_index: int = 0,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        for i, lot in enumerate(lots):
            global_index = start_index + i
            desc = lot.get("description", "Лот")
            if len(desc) > 30:
                desc = desc[:29] + "…"
            medals = ("🥇", "🥈", "🥉")
            button_text = (
                f"{medals[global_index]} {desc}"
                if global_index < len(medals)
                else desc
            )
            builder.row(styled_button(
                text=button_text,
                callback_data=(
                    f"{StatisticsKeyboards.LOT_DETAIL}:{account_id}:"
                    f"{global_index}:{page}"
                ),
                style="primary",
            ))

        StatisticsKeyboards._add_pagination(
            builder,
            account_id,
            "lots",
            StatisticsKeyboards.LOT_STATS,
            page,
            total_pages,
        )

        builder.row(
            styled_button(
                text="📦 Продажи",
                callback_data=f"{StatisticsKeyboards.LOT_SORT}:{account_id}:sales:{page}",
                style="success" if sort_by == "sales" else "primary",
            ),
            styled_button(
                text="💰 Выручка",
                callback_data=f"{StatisticsKeyboards.LOT_SORT}:{account_id}:revenue:{page}",
                style="success" if sort_by == "revenue" else "primary",
            ),
            styled_button(
                text="↩️ Возвраты",
                callback_data=f"{StatisticsKeyboards.LOT_SORT}:{account_id}:refunds:{page}",
                style="success" if sort_by == "refunds" else "primary",
            ),
        )
        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=f"{StatisticsKeyboards.LOT_STATS}:{account_id}",
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_ACCOUNT}:{account_id}",
        ))
        return builder.as_markup()

    @staticmethod
    def lot_detail(account_id: int, page: int = 1, s=None) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_LOTS}:{account_id}:{page}",
        ))
        return builder.as_markup()

    @staticmethod
    def order_detail_back(
        account_id: int,
        back_to: str = "orders",
        page: int = 1,
        order_id: str | None = None,
        order_url: str | None = None,
        show_refund: bool = True,
        s=None,
    ) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        if order_id:
            builder.row(
                InlineKeyboardButton(
                    text="📦 Заказ",
                    url=order_url or f"https://funpay.com/orders/{order_id}/",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="✏️ Написать",
                    callback_data=f"ntf_write:{account_id}:{order_id}",
                    style="primary",
                ),
            )
            builder.row(
                InlineKeyboardButton(
                    text="📋 Заготовки",
                    callback_data=f"ntf_templates:{account_id}:{order_id}",
                    style="primary",
                ),
                *(
                    [InlineKeyboardButton(
                        text="↩️ Возврат",
                        callback_data=f"ntf_refund:{account_id}:{order_id}",
                        style="danger",
                    )]
                    if show_refund else []
                ),
            )
            builder.row(InlineKeyboardButton(
                text="📜 История",
                callback_data=f"ntf_history:{order_id}",
                style="primary",
            ))
        if back_to == "orders":
            cb = f"{StatisticsKeyboards.ACTIVE_ORDERS}:{account_id}:{page}"
        elif back_to == "sales":
            cb = f"{StatisticsKeyboards.RECENT_SALES}:{account_id}:{page}"
        else:
            cb = f"{StatisticsKeyboards.RECENT_REFUNDS}:{account_id}:{page}"
        builder.row(styled_button(text="‹ Назад", callback_data=cb))
        return builder.as_markup()

    @staticmethod
    def empty_list_back(account_id: int, s=None) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder()
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=f"{StatisticsKeyboards.BACK_ACCOUNT}:{account_id}",
        ))
        return builder.as_markup()

    @staticmethod
    def combined_stats(s=None) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        builder.row(styled_button(
            text="🔄 Обновить",
            callback_data=StatisticsKeyboards.COMBINED_REFRESH,
            style="primary",
        ))
        builder.row(styled_button(
            text="‹ Назад",
            callback_data=StatisticsKeyboards.BACK_LIST,
        ))
        return builder.as_markup()

    @staticmethod
    def orders_page_input_cancel(
        account_id: int,
        list_kind: str = "orders",
        page: int = 1,
        s=None,
    ) -> InlineKeyboardMarkup:
        if s is None:
            s = _ru
        builder = InlineKeyboardBuilder()
        prefixes = {
            "orders": StatisticsKeyboards.ACTIVE_ORDERS,
            "sales": StatisticsKeyboards.RECENT_SALES,
            "refunds": StatisticsKeyboards.RECENT_REFUNDS,
            "lots": StatisticsKeyboards.LOT_STATS,
        }
        builder.row(styled_button(
            text="❌ Отмена",
            callback_data=(
                f"{prefixes.get(list_kind, StatisticsKeyboards.ACTIVE_ORDERS)}:"
                f"{account_id}:{page}"
            ),
            style="danger",
        ))
        return builder.as_markup()

    @staticmethod
    def _format_price(price: float) -> str:
        if price == int(price):
            return f"{int(price):,}".replace(",", " ")
        return f"{price:,.2f}".replace(",", " ")

    @staticmethod
    def _add_pagination(
        builder: InlineKeyboardBuilder,
        account_id: int,
        list_kind: str,
        list_prefix: str,
        page: int,
        total_pages: int,
    ) -> None:
        total_pages = max(1, total_pages)
        previous_callback = (
            f"{list_prefix}:{account_id}:{page - 1}"
            if page > 1 else StatisticsKeyboards.NOOP
        )
        next_callback = (
            f"{list_prefix}:{account_id}:{page + 1}"
            if page < total_pages else StatisticsKeyboards.NOOP
        )
        builder.row(
            styled_button(
                "◀️",
                previous_callback,
                style="primary" if page > 1 else None,
            ),
            styled_button(
                f"{page} / {total_pages}",
                (
                    f"{StatisticsKeyboards.LIST_PAGE_INPUT}:{list_kind}:"
                    f"{account_id}:{total_pages}:{page}"
                ),
                style=None,
            ),
            styled_button(
                "▶️",
                next_callback,
                style="primary" if page < total_pages else None,
            ),
        )
