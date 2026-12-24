from __future__ import annotations


def amount_text(order: dict) -> str | None:
    price = order.get("price")
    if price in (None, ""):
        price = order.get("seller_amount")
    try:
        number = float(str(price))
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return f"{number:g} {order.get('currency') or '₽'}"


def order_date(order: dict) -> str | None:
    text = " ".join(x for x in (str(order.get("date") or "").strip(), str(order.get("time") or "").strip()) if x)
    return text or None
