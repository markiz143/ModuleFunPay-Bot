from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any


REMINDER_TEMPLATE_VARIABLES_HTML = (
    "<b>Переменные:</b>\n"
    "• <code>$date</code> — дата ДД.ММ.ГГГГ\n"
    "• <code>$date_text</code> — дата <i>1 января</i>\n"
    "• <code>$full_date_text</code> — дата <i>1 января 2001 года</i>\n"
    "• <code>$time</code> — время ЧЧ:ММ\n"
    "• <code>$full_time</code> — время ЧЧ:ММ:СС\n"
    "• <code>$username</code> — ник покупателя\n"
    "• <code>$order_id</code> — номер заказа\n"
    "• <code>$order_link</code> — ссылка на заказ\n"
    "• <code>$order_title</code> — название лота\n"
    "• <code>$amount</code> — сумма заказа\n"
    "• <code>$my_name</code> — ваш ник"
)


def render_reminder_template(
    template: str,
    order: dict[str, Any],
    order_details: dict[str, Any] | None = None,
    *,
    seller_name: str = "",
    timezone_offset: "float | tzinfo" = 3.0,
) -> str:
    details = order_details or {}
    from services.timezone_defaults import timezone_for_offset

    now = datetime.now(
        timezone_offset if isinstance(timezone_offset, tzinfo) else timezone_for_offset(timezone_offset)
    )
    months_ru = (
        "",
        "января",
        "февраля",
        "марта",
        "апреля",
        "мая",
        "июня",
        "июля",
        "августа",
        "сентября",
        "октября",
        "ноября",
        "декабря",
    )
    order_id = str(order.get("order_id") or details.get("order_id") or "")
    variables = {
        "full_date_text": (
            f"{now.day} {months_ru[now.month]} {now.year} года"
        ),
        "date_text": f"{now.day} {months_ru[now.month]}",
        "full_time": now.strftime("%H:%M:%S"),
        "order_title": (
            details.get("lot_name")
            or details.get("title")
            or details.get("description")
            or order.get("description")
            or order.get("title")
            or ""
        ),
        "order_link": (
            f"https://funpay.com/orders/{order_id}/" if order_id else ""
        ),
        "order_id": order_id,
        "username": (
            order.get("buyer")
            or details.get("buyer")
            or details.get("username")
            or ""
        ),
        "amount": (
            order.get("price")
            if order.get("price") is not None
            else details.get("price", "")
        ),
        "my_name": seller_name,
        "date": now.strftime("%d.%m.%Y"),
        "time": now.strftime("%H:%M"),
    }

    result = template
    for name in sorted(variables, key=len, reverse=True):
        result = result.replace(f"${name}", str(variables[name]))
    return result
