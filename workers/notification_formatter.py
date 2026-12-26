from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from telegram.keyboards.ui import section_separator, styled_button
from services.account_errors import humanize_account_error


def _get_s(user_id=None):
    if user_id is not None:
        try:
            from telegram.locales import get_strings
            return get_strings(user_id)
        except Exception:
            pass
    from telegram.locales import ru
    return ru


_profile_ids: dict[str, int] = {}


def funpay_profile_ref(username: str) -> int | str:
    # FunPay открывает профиль только по номеру, по нику отвечает 404.
    if username in _profile_ids:
        return _profile_ids[username]
    try:
        from database.models import FunPayAccount
        from database.session import get_session_sync

        with get_session_sync() as session:
            row = session.query(FunPayAccount.funpay_user_id).filter_by(username=username).first()
    except Exception:
        return username
    if not row or not row[0]:
        return username
    _profile_ids[username] = int(row[0])
    return _profile_ids[username]


def _funpay_account_url(username: str) -> str:
    return f"https://funpay.com/users/{funpay_profile_ref(username)}/"


def _funpay_order_url(order_id: str) -> str:
    return f"https://funpay.com/orders/{order_id}/"


def _funpay_lot_url(lot_id: int) -> str:
    return f"https://funpay.com/lots/offer?id={lot_id}"


def _funpay_chat_url(chat_id: str) -> str:
    return f"https://funpay.com/chat/?node={chat_id}"


def _escape_html(text: str) -> str:
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;"))


QUOTE_EXPAND_CHARS = 300
QUOTE_EXPAND_LINES = 5
QUOTE_MAX_CHARS = 3300


def quote_block(text: str, *, code: bool = False, limit: int = QUOTE_MAX_CHARS) -> str:
    value = (text or "").strip()
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    body = _escape_html(value)
    if code:
        body = f"<code>{body}</code>"
    long_text = len(value) > QUOTE_EXPAND_CHARS or value.count("\n") >= QUOTE_EXPAND_LINES
    tag = "blockquote expandable" if long_text else "blockquote"
    return f"<{tag}>{body}</blockquote>"


def _format_box(lines: list[tuple[str, str]]) -> str:
    formatted_lines = []
    for label, value in lines:
        if "<" in value:
            formatted_lines.append(f"{label} {value}")
        else:
            formatted_lines.append(f"{label} <code>{value}</code>")

    return "\n".join(formatted_lines)


def _plural_ru(value: int, one: str, few: str, many: str) -> str:
    value = abs(int(value))
    if value % 10 == 1 and value % 100 != 11:
        return one
    if value % 10 in (2, 3, 4) and value % 100 not in (12, 13, 14):
        return few
    return many


def _format_report_amount(value) -> str:
    if value is None:
        return "нет данных"
    amount = round(float(value), 2)
    if amount == 0:
        amount = 0.0
    formatted = f"{amount:,.2f}".replace(",", " ")
    return formatted.rstrip("0").rstrip(".")


def _format_report_money(value) -> str:
    formatted = _format_report_amount(value)
    return formatted if value is None else f"{formatted} ₽"


def format_new_order_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    lot_id: int | None,
    buyer: str,
    price: float,
    date_str: str,
    time_str: str,
    chat_id: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        text = (
            f"📦 Новый заказ! <code>#{order_id}</code> • "
            f"<code>{_escape_html(lot_name)}</code> • <code>{int(price)} ₽</code>"
        )
        builder = InlineKeyboardBuilder()
        row_buttons = []
        if chat_id:
            row_buttons.append(InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"))
        builder.row(*row_buttons)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", lot_link),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("💰 Сумма:", f"{int(price)} ₽"),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = f"📦 Новый заказ! — {account_link}\n\n{box}"

        builder = InlineKeyboardBuilder()
        if chat_id:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)),
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        else:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates:{order_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_refund, callback_data=f"ntf_refund:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history:{order_id}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_new_message_notification(
    account_name: str,
    chat_name: str,
    message_text: str,
    date_str: str,
    time_str: str,
    chat_id: int,
    image_name: str | None = None,
    image_url: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
    account_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    chat_target = (
        f"{account_id}:{chat_id}"
        if account_id is not None
        else str(chat_id)
    )

    if is_brief:
        if image_url:
            text = (
                f"💬 <i>{_escape_html(chat_name)}</i>: "
                f'📷 <a href="{image_url}">{_escape_html(image_name or "Изображение")}</a>'
            )
        else:
            text = (
                f"💬 <i>{_escape_html(chat_name)}</i>: "
                f"<code>{_escape_html(message_text)}</code>"
            )
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(str(chat_id))),
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_reply:{chat_target}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates_chat:{chat_target}"),
        )
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("👤 От:", _escape_html(chat_name)),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        if image_url:
            text = (
                f"💬 Новое сообщение! — {account_link}\n\n"
                f"{box}\n\n"
                f'📷 <a href="{image_url}">Изображение</a>'
            )
        else:
            text = (
                f"💬 Новое сообщение! — {account_link}\n\n"
                f"{box}\n\n"
                f"Сообщение:\n"
                f"{quote_block(message_text, code=True)}"
            )

        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(str(chat_id))),
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_reply:{chat_target}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates_chat:{chat_target}"),
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history_chat:{chat_target}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_order_confirmed_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    lot_id: int | None,
    buyer: str,
    price: float,
    date_str: str,
    time_str: str,
    chat_id: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        text = (
            f"✅ Заказ <code>#{order_id}</code> подтверждён • "
            f"<code>{int(price)} ₽</code> • <code>{_escape_html(buyer)}</code>"
        )
        builder = InlineKeyboardBuilder()
        row_buttons = []
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)))
        if chat_id:
            row_buttons.append(InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"))
        builder.row(*row_buttons)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", lot_link),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("💰 Сумма:", f"{int(price)} ₽"),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = f"✅ Заказ подтверждён! — {account_link}\n\n{box}"

        builder = InlineKeyboardBuilder()
        if chat_id:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
                InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)),
            )
        else:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates:{order_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history:{order_id}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_item_delivered_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    lot_id: int | None,
    buyer: str,
    price: float,
    item_data: str,
    remaining_stock: int,
    date_str: str,
    time_str: str,
    chat_id: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        text = (
            f"📤 Товар выдан! • <code>#{order_id}</code> • "
            f"<code>{_escape_html(lot_name)}</code> • <code>{int(price)} ₽</code> • "
            f"<code>Остаток: {remaining_stock} шт.</code>"
        )
        builder = InlineKeyboardBuilder()
        row_buttons = []
        if chat_id:
            row_buttons.append(InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"))
        builder.row(*row_buttons)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", lot_link),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("💰 Сумма:", f"{int(price)} ₽"),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
            ("📦 Остаток:", f"{remaining_stock} шт."),
        ])

        text = (
            f"📤 Товар выдан! — {account_link}\n\n"
            f"{box}\n\n"
            f"📤 Выдано:\n"
            f"<blockquote><code>{_escape_html(item_data)}</code></blockquote>"
        )

        builder = InlineKeyboardBuilder()
        if chat_id:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)),
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        else:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates:{order_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history:{order_id}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_review_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    lot_id: int | None,
    buyer: str,
    stars: int,
    review_text: str,
    auto_response: str | None,
    date_str: str,
    time_str: str,
    chat_id: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    stars_display = "⭐" * stars

    if is_brief:
        text = (
            f"💬 Новый отзыв! {stars_display} • <code>#{order_id}</code> • "
            f"<code>{_escape_html(buyer)}</code>"
        )
        if review_text:
            text += f"\n\nОтзыв:\n<code>{_escape_html(review_text)}</code>"

        builder = InlineKeyboardBuilder()
        row_buttons = []
        if chat_id:
            row_buttons.append(InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"))
        builder.row(*row_buttons)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", lot_link),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("⭐ Оценка:", stars_display),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = f"⭐ Новый отзыв! — {account_link}\n\n{box}\n\n"

        if review_text:
            text += f"Текст отзыва:\n<blockquote><code>{_escape_html(review_text)}</code></blockquote>\n\n"

        if auto_response:
            text += f"Автоответ:\n<blockquote><code>{_escape_html(auto_response)}</code></blockquote>"

        builder = InlineKeyboardBuilder()
        if chat_id:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)),
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        else:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates:{order_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history:{order_id}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_low_stock_warning_notification(
    account_name: str,
    lot_name: str,
    lot_id: int | None,
    remaining: int,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        text = (
            f"⚠️ Товар заканчивается! • {lot_link} • "
            f"Осталось <code>{remaining} шт.</code>"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Добавить товары", callback_data=f"ntf_add_items:{lot_id or 0}")
        builder.button(text="📦 К лоту", callback_data=f"ntf_lot:{lot_id or 0}")
        builder.adjust(1)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🏷️ Лот:", lot_link),
            ("📦 Осталось:", f"{remaining} шт."),
            ("⚠️ Статус:", "Товар заканчивается"),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = (
            f"⚠️ Товар заканчивается! — {account_link}\n\n"
            f"{box}\n\n"
            f"⚠️ Осталось мало товара.\n"
            f"Пополните лот чтобы избежать\n"
            f"простоя."
        )

        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Добавить товары", callback_data=f"ntf_add_items:{lot_id or 0}")
        builder.button(text="📦 К лоту", callback_data=f"ntf_lot:{lot_id or 0}")
        builder.adjust(1)
        keyboard = builder.as_markup()

    return text, keyboard


def format_out_of_stock_notification(
    account_name: str,
    lot_name: str,
    lot_id: int | None,
    date_str: str,
    time_str: str,
    is_deactivated: bool = True,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        if is_deactivated:
            text = f"❌ Товар закончился! • {lot_link} • <code>Лот деактивирован</code>"
        else:
            text = f"❌ Товар закончился! • {lot_link}"
        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Добавить товары", callback_data=f"ntf_add_items:{lot_id or 0}")
        builder.button(text="📦 К лоту", callback_data=f"ntf_lot:{lot_id or 0}")
        builder.adjust(1)
        keyboard = builder.as_markup()
    else:
        if is_deactivated:
            box = _format_box([
                ("🏷️ Лот:", lot_link),
                ("📦 Осталось:", "0 шт."),
                ("📴 Статус:", "Деактивирован"),
                ("📅 Дата:", date_str),
                ("🕐 Время:", time_str),
            ])

            text = (
                f"❌ Товар закончился! — {account_link}\n\n"
                f"{box}\n\n"
                f"⚠️ Лот скрыт на FunPay.\n"
                f"Добавьте товары чтобы\n"
                f"восстановить лот."
            )
        else:
            box = _format_box([
                ("🏷️ Лот:", lot_link),
                ("📦 Осталось:", "0 шт."),
                ("📅 Дата:", date_str),
                ("🕐 Время:", time_str),
            ])

            text = (
                f"❌ Товар закончился! — {account_link}\n\n"
                f"{box}\n\n"
                f"⚠️ Товар закончился.\n"
                f"Добавьте товары чтобы\n"
                f"продолжить продажи."
            )

        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Добавить товары", callback_data=f"ntf_add_items:{lot_id or 0}")
        builder.button(text="📦 К лоту", callback_data=f"ntf_lot:{lot_id or 0}")
        builder.adjust(1)
        keyboard = builder.as_markup()

    return text, keyboard


def format_account_down_notification(
    account_name: str,
    reason: str,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    account_display = f"<code>{_escape_html(account_name)}</code>"
    reason = humanize_account_error(reason)

    if is_brief:
        text = (
            f"🔴 <b>Аккаунт</b> {account_display} <b>отключился</b>\n\n"
            f"⚠️ Причина: <code>{_escape_html(reason)}</code>"
        )
        builder = InlineKeyboardBuilder()
        builder.row(
            styled_button(
                text="🔄 Переподключить",
                callback_data=f"ntf_reconnect:{account_name}",
                style="success",
            ),
            styled_button(
                text="🔑 Обновить ключ",
                callback_data=f"ntf_update_key:{account_name}",
                style="primary",
            ),
        )
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("👤 Аккаунт:", account_display),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
            ("⚠️ Причина:", _escape_html(reason)),
        ])

        text = (
            f"🔴 <b>Аккаунт отключился</b>\n"
            f"{section_separator('Аккаунт отключился')}\n\n"
            f"{box}"
        )

        builder = InlineKeyboardBuilder()
        builder.row(
            styled_button(
                text="🔄 Переподключить",
                callback_data=f"ntf_reconnect:{account_name}",
                style="success",
            ),
            styled_button(
                text="🔑 Обновить ключ",
                callback_data=f"ntf_update_key:{account_name}",
                style="primary",
            ),
        )
        builder.row(styled_button(
            text="👤 К аккаунту",
            callback_data=f"ntf_account:{account_name}",
        ))
        keyboard = builder.as_markup()

    return text, keyboard


def format_account_restored_notification(
    account_name: str,
    downtime_minutes: int,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup | None]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'

    if is_brief:
        text = f"🟢 Аккаунт {account_link} восстановлен"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                text="👤 К аккаунту",
                callback_data=f"ntf_account:{account_name}",
            ),
        ]])
    else:
        box = _format_box([
            ("👤 Аккаунт:", account_link),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = (
            f"🟢 <b>Аккаунт восстановлен!</b>\n\n"
            f"{box}"
        )

        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                text="👤 К аккаунту",
                callback_data=f"ntf_account:{account_name}",
            ),
        ]])

    return text, keyboard


def format_proxy_down_notification(
    account_name: str,
    reason: str,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    reason = humanize_account_error(reason)

    if is_brief:
        text = (
            f"🔴 <b>Прокси аккаунта {account_link} отключился</b>\n\n"
            f"⚠️ Причина: <code>{_escape_html(reason)}</code>"
        )
        builder = InlineKeyboardBuilder()
        builder.row(
            styled_button(
                text="🔄 Проверить",
                callback_data=f"ntf_check_proxy:{account_name}",
                style="success",
            ),
            styled_button(
                text="🌐 Обновить",
                callback_data=f"ntf_update_proxy:{account_name}",
                style="primary",
            ),
        )
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("👤 Аккаунт:", account_link),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = (
            f"🔴 <b>Прокси отключился</b>\n"
            f"{section_separator('Прокси отключился')}\n\n"
            f"{box}"
        )

        builder = InlineKeyboardBuilder()
        builder.row(
            styled_button(
                text="🔄 Проверить",
                callback_data=f"ntf_check_proxy:{account_name}",
                style="success",
            ),
            styled_button(
                text="🌐 Обновить",
                callback_data=f"ntf_update_proxy:{account_name}",
                style="primary",
            ),
        )
        builder.row(styled_button(
            text="👤 К аккаунту",
            callback_data=f"ntf_account:{account_name}",
        ))
        keyboard = builder.as_markup()

    return text, keyboard


def format_proxy_restored_notification(
    account_name: str,
    downtime_minutes: int,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup | None]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'

    if is_brief:
        text = f"🟢 Прокси аккаунта {account_link} восстановлен!"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                text="👤 К аккаунту",
                callback_data=f"ntf_account:{account_name}",
            ),
        ]])
    else:
        box = _format_box([
            ("👤 Аккаунт:", account_link),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = (
            f"🟢 <b>Прокси восстановлен!</b>\n\n"
            f"{box}"
        )

        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            styled_button(
                text="👤 К аккаунту",
                callback_data=f"ntf_account:{account_name}",
            ),
        ]])

    return text, keyboard


def format_lot_raised_notification(
    account_name: str,
    lots_raised: int,
    lots_skipped: int,
    next_raise_minutes: int,
    date_str: str,
    time_str: str,
    is_brief: bool = False,
) -> tuple[str, InlineKeyboardMarkup | None]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'

    if is_brief:
        text = (
            f"📤 Поднято <code>{lots_raised}</code> лотов — {account_link} • "
            f"<code>{time_str}</code> • След. через <code>{next_raise_minutes} мин</code>"
        )
        keyboard = None
    else:
        box = _format_box([
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
            ("📤 Поднято лотов:", str(lots_raised)),
            ("⏱️ Следующее:", f"через {next_raise_minutes} мин"),
        ])

        text = f"📤 Лоты подняты! — {account_link}\n\n{box}"
        keyboard = None

    return text, keyboard


def format_refund_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    lot_id: int | None,
    buyer: str,
    price: float,
    date_str: str,
    time_str: str,
    chat_id: str | None = None,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'

    if lot_id:
        lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
    else:
        lot_link = _escape_html(lot_name)

    if is_brief:
        text = (
            f"↩️ Возврат <code>#{order_id}</code> • <code>{_escape_html(lot_name)}</code> • "
            f"<code>{int(price)} ₽</code>"
        )
        builder = InlineKeyboardBuilder()
        row_buttons = []
        if chat_id:
            row_buttons.append(InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)))
        row_buttons.append(InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"))
        builder.row(*row_buttons)
        keyboard = builder.as_markup()
    else:
        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", lot_link),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("💰 Сумма:", f"{int(price)} ₽"),
            ("📅 Дата:", date_str),
            ("🕐 Время:", time_str),
        ])

        text = f"↩️ Возврат средств! — {account_link}\n\n{box}"

        builder = InlineKeyboardBuilder()
        if chat_id:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_chat, url=_funpay_chat_url(chat_id)),
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        else:
            builder.row(
                InlineKeyboardButton(text=s.notif_btn_order, url=_funpay_order_url(order_id)),
            )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_write, callback_data=f"ntf_write:{order_id}"),
            InlineKeyboardButton(text=s.notif_btn_templates, callback_data=f"ntf_templates:{order_id}"),
        )
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_history, callback_data=f"ntf_history:{order_id}"),
        )
        keyboard = builder.as_markup()

    return text, keyboard


def format_daily_report_notification(
    account_name: str,
    date_str: str,
    stats: dict,
    settings=None,
) -> tuple[str, InlineKeyboardMarkup]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{_escape_html(account_name)}</a>'

    lines = []

    if not settings or settings.report_include_orders:
        lines.append("📦 Заказы")
        lines.append(f"├ Продажи:  <code>{stats.get('orders_sales', 0)}</code>")
        lines.append(f"├ Подтверждено:  <code>{stats.get('orders_confirmed', 0)}</code>")
        lines.append(f"└ Возвратов:  <code>{stats.get('orders_refunded', 0)}</code>")
        lines.append("")

    if not settings or settings.report_include_finances:
        lines.append("💰 Финансы")
        withdrawal_label = (
            "Выведено (ботом)"
            if stats.get("withdrawal_source") == "module_only"
            else "Выведено"
        )
        lines.append(
            f"├ {withdrawal_label}:  <code>{_format_report_money(stats.get('withdrawn_amount', 0))}</code>"
        )
        lines.append(
            f"└ Комиссия FunPay:  <code>{_format_report_money(stats.get('withdrawal_commission'))}</code>"
        )
        lines.append("")

    if not settings or settings.report_include_automation:
        lines.append("🤖 Автоматизация")
        lines.append(f"├ Автовыдач:  <code>{stats.get('auto_deliveries', 0)}</code>")
        lines.append(f"├ Поднято лотов:  <code>{stats.get('lots_raised', stats.get('raises', 0))}</code>")
        lines.append(f"├ Автоответов:  <code>{stats.get('auto_replies', 0)}</code>")
        lines.append(f"└ Ответов на отзывы:  <code>{stats.get('review_replies', 0)}</code>")
        lines.append("")

    if not settings or settings.report_include_communication:
        lines.append("💬 Коммуникация")
        lines.append(f"├ Сообщений получено:  <code>{stats.get('messages_received', 0)}</code>")
        lines.append(f"├ Сообщений отправлено:  <code>{stats.get('messages_sent', 0)}</code>")
        lines.append(f"└ Новых диалогов:  <code>{stats.get('new_chats', 0)}</code>")
        lines.append("")

    if not settings or settings.report_include_reviews:
        lines.append("⭐ Отзывы")

        reviews_total = stats.get('reviews_total', 0)

        if reviews_total == 0:
            lines.append(f"└ Получено:  <code>0</code>")
        else:
            lines.append(f"├ Получено:  <code>{reviews_total}</code>")

            reviews_by_stars = stats.get('reviews_by_stars', {})
            for stars in [5, 4, 3, 2, 1]:
                count = reviews_by_stars.get(stars, 0)
                if count > 0:
                    star_emoji = "⭐" * stars
                    lines.append(f"├ {star_emoji}:  <code>{count}</code>")

            lines.append(f"└ Средняя оценка:  <code>{stats.get('avg_rating', 0)}</code>")

        lines.append("")

    if not settings or settings.report_include_items:
        lines.append("📦 Товары")
        lines.append(f"├ Выдано:  <code>{stats.get('items_delivered', 0)} шт.</code>")
        lines.append(f"└ Осталось всего:  <code>{stats.get('items_remaining', 0)} шт.</code>")
        lots_low_stock = stats.get('lots_low_stock', 0)
        if stats.get('configured_auto_delivery_lots', 0) and lots_low_stock:
            lots_word = _plural_ru(lots_low_stock, "лот", "лота", "лотов")
            lines[-1] = lines[-1].replace("└", "├", 1)
            lines.append(f"└ ⚠️ Заканчивается:  <code>{lots_low_stock} {lots_word}</code>")
        lines.append("")

    if not settings or settings.report_include_balance:
        lines.append("💰 Баланс")
        lines.append(
            f"└ Доступно к выводу:  <code>{_format_report_money(stats.get('balance_available', 0))}</code>"
        )
        lines.append("")

    if (not settings or settings.report_include_top_lots) and stats.get('top_lots'):
        top_lots = stats.get('top_lots', [])
        lines.append("📊 Топ-3 лотов за день")
        medals = ["🥇", "🥈", "🥉"]
        for i, lot in enumerate(top_lots[:3]):
            medal = medals[i] if i < len(medals) else "  "
            lot_name = lot.get('name', 'Неизвестно')
            lot_id = lot.get('id')
            sales = lot.get('sales', 0)

            if lot_id:
                lot_link = f'<a href="{_funpay_lot_url(lot_id)}">{_escape_html(lot_name)}</a>'
            else:
                lot_link = _escape_html(lot_name)

            sales_word = _plural_ru(sales, "продажа", "продажи", "продаж")
            lines.append(f"{medal} {lot_link} — <code>{sales} {sales_word}</code>")
            if i < len(top_lots[:3]) - 1:
                lines.append("")

    box_content = "\n".join(lines)

    text = f"📊 Дневной отчёт — {account_link}\n\n📅 <code>{date_str}</code>\n\n{box_content}"

    keyboard = InlineKeyboardBuilder().as_markup()

    return text, keyboard


def format_reminder_sent_notification(
    account_id: int,
    account_name: str,
    reminders: list[dict],
) -> tuple[str, str, InlineKeyboardMarkup, InlineKeyboardMarkup]:
    account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
    count = len(reminders)

    lines = [f"🔔 Напоминания отправлены! — {account_link}", ""]
    lines.append(f"📤 Отправлено: <code>{count}</code>")
    lines.append("")
    lines.append("📋 Список заказов:")

    for reminder in reminders[:5]:
        order_id = reminder.get("order_id", "")
        buyer = reminder.get("buyer", "")
        order_link = f'<a href="{_funpay_order_url(order_id)}">#{order_id}</a>'
        lines.append(f"├ {order_link} • <code>{_escape_html(buyer)}</code>")

    if count > 5:
        lines.append(f"└ ... и ещё <code>{count - 5}</code>")

    text_detailed = "\n".join(lines)

    text_brief = f"🔔 Напоминания отправлены! • {account_link}\n\nОтправлено <code>{count}</code>"

    builder_detailed = InlineKeyboardBuilder()
    builder_detailed.row(
        InlineKeyboardButton(text="📋 Активные заказы", callback_data=f"set_so:orders:{account_id}"),
    )
    keyboard_detailed = builder_detailed.as_markup()

    builder_brief = InlineKeyboardBuilder()
    builder_brief.row(
        InlineKeyboardButton(text="📋 Активные заказы", callback_data=f"set_so:orders:{account_id}"),
    )
    keyboard_brief = builder_brief.as_markup()

    return text_detailed, text_brief, keyboard_detailed, keyboard_brief


def format_balance_notification(
    account_name: str,
    balance: float,
    threshold: float,
    is_brief: bool = False,
) -> tuple[str, None]:
    if is_brief:
        text = (
            f"💰 Баланс <code>{balance:.0f}₽</code> достиг порога "
            f"<code>{threshold:.0f}₽</code> — {account_name}"
        )
    else:
        account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
        text = (
            f"💰 <b>Уведомление о балансе</b>\n\n"
            f"├ Аккаунт: <code>{account_name}</code>\n"
            f"├ Баланс: <code>{balance:.0f} ₽</code>\n"
            f"└ Порог: <code>{threshold:.0f} ₽</code>"
        )
    return text, None


def format_auto_refund_notification(
    account_name: str,
    order_id: str,
    lot_name: str,
    buyer: str,
    stars: int,
    amount: float,
    refund_ok: bool,
    review_deleted: bool,
    message_sent: bool,
    is_brief: bool = False,
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    s = _get_s(user_id)
    stars_display = "⭐" * stars
    amount_str = f"{amount:.0f}" if amount == int(amount) else f"{amount:.2f}"
    order_url = _funpay_order_url(order_id)

    if is_brief:
        status = "Автовозврат выполнен!" if refund_ok else "Ошибка автовозврата!"
        text = (
            f"🔄 {status} • <code>#{order_id}</code> • "
            f"<code>{_escape_html(buyer)}</code> • {stars_display} • "
            f"<code>{amount_str} ₽</code>"
        )
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_order, url=order_url),
        )
        kb = builder.as_markup()
    else:
        account_link = f'<a href="{_funpay_account_url(account_name)}">{account_name}</a>'
        order_link = f'<a href="{order_url}">#{order_id}</a>'

        box = _format_box([
            ("🆔 Заказ:", order_link),
            ("🏷️ Лот:", _escape_html(lot_name)),
            ("👤 Покупатель:", _escape_html(buyer)),
            ("⭐ Оценка:", stars_display),
            ("💰 Сумма:", f"{amount_str} ₽"),
        ])

        text = f"↩️ Автовозврат! — {account_link}\n\n{box}"
        if not refund_ok:
            text += f"\n\nРезультат:\n  {s.af_notification_error}"

        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text=s.notif_btn_order, url=order_url),
        )
        kb = builder.as_markup()

    return text, kb
