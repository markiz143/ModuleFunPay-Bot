# После возврата бот не отвечает на команды по этому заказу.
from __future__ import annotations

import logging
import re

from sqlalchemy import exists, func

from database.models import OrderLog
from database.session import get_session_sync

logger = logging.getLogger("services.refunded_orders")

REFUNDED = "refunded"
_ORDER_NUMBER = re.compile(r"(?<![A-Za-z0-9/=_-])[A-Za-z0-9]{6,12}(?![A-Za-z0-9/=_-])")


def live_order(model, order_column: str = "order_id"):
    return ~exists().where(
        OrderLog.account_id == model.account_id,
        OrderLog.order_id == getattr(model, order_column),
        OrderLog.status == REFUNDED,
    )


def refunded_ids(session, account_id: int, order_ids) -> set[str]:
    wanted = {str(order_id) for order_id in order_ids if order_id}
    if not wanted:
        return set()
    rows = session.query(OrderLog.order_id).filter(
        OrderLog.account_id == account_id, OrderLog.order_id.in_(wanted), OrderLog.status == REFUNDED,
    ).all()
    return {str(order_id) for (order_id,) in rows}


def names_refunded_order(session, account_id: int, text: str | None) -> bool:
    numbers = {number.upper() for number in _ORDER_NUMBER.findall(text or "")}
    return bool(numbers) and bool(refunded_ids(session, account_id, numbers))


def looks_like_command(text: str | None) -> bool:
    return bool(re.match(r"\s*[!/.+\-]", text or ""))


def only_refunded(account_id: int, buyer: str | None) -> bool:
    if not buyer:
        return False
    try:
        with get_session_sync() as session:
            rows = session.query(OrderLog.status, func.count(OrderLog.id)).filter(
                OrderLog.account_id == account_id, OrderLog.buyer == buyer,
            ).group_by(OrderLog.status).all()
    except Exception:
        logger.exception("[%s] refunded orders of the buyer were not checked", account_id)
        return False
    return {str(status) for status, _count in rows} == {REFUNDED}
