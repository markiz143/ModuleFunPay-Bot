from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger("services.lot_pricing")

COEFFICIENT_TTL_SECONDS = 6 * 3600
_cache: dict[int, tuple[float, float]] = {}
_lock = threading.Lock()


def nice_buyer_price(value: float) -> float:
    value = float(value)
    if value <= 0:
        return 0.0
    if value < 100:
        step = 5
    elif value < 1000:
        step = 10
    else:
        step = 50
    rounded = int(value / step + 0.5) * step
    if rounded <= 0:
        rounded = max(1, int(value + 0.5))
    return float(rounded)


def buyer_price(my_price: float, coefficient: float) -> float:
    return round(float(my_price) * float(coefficient), 2)


def seller_price(buyer: float, coefficient: float) -> float:
    return round(float(buyer) / float(coefficient), 2)


def commission_coefficient(fp, node_id: int) -> float | None:
    node_id = int(node_id)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(node_id)
        if hit and now - hit[1] < COEFFICIENT_TTL_SECONDS:
            return hit[0]
    getter = getattr(fp, "get_commission_coefficient", None)
    if getter is None:
        return None
    try:
        value = getter(node_id)
    except Exception as error:
        logger.warning("Commission of node %s unknown: %s", node_id, error)
        return None
    if value:
        with _lock:
            _cache[node_id] = (float(value), now)
    return value


def format_rub(value: float | None) -> str:
    if value is None:
        return "—"
    amount = round(float(value), 2)
    if amount.is_integer():
        text = f"{int(amount):,}".replace(",", " ")
    else:
        text = f"{amount:,.2f}".replace(",", " ").rstrip("0").rstrip(".")
    return f"{text} ₽"
