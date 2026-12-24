from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import String, case, cast, desc, distinct, func, literal

from database.models import (
    AutoDeliveryProduct,
    AutoDeliveryLotConfig,
    ChatLog,
    DeliveryLog,
    MessageLog,
    OrderLog,
    RaiseLog,
    ReviewLog,
    WithdrawalLog,
)
from services.finance_report import withdrawal_totals

LOW_STOCK_THRESHOLD = 3
AUTOMATED_MESSAGE_TYPES = (
    "auto_reply",
    "command",
    "gpt_consultant",
    "offline",
    "welcome",
)


def _in_period(column, period_start: datetime, period_end: datetime):
    return column >= period_start, column < period_end


def _transition_column(name: str):
    return getattr(OrderLog, name, OrderLog.created_at)


def collect_daily_report_stats(
    session,
    account_id: int,
    period_start: datetime,
    period_end: datetime,
    *,
    balance_available: float,
    fp_account=None,
) -> dict[str, Any]:
    created_period = _in_period(OrderLog.created_at, period_start, period_end)
    sales_count = session.query(func.count(distinct(OrderLog.order_id))).filter(
        OrderLog.account_id == account_id,
        *created_period,
    ).scalar() or 0

    confirmed_at = _transition_column("confirmed_at")
    refunded_at = _transition_column("refunded_at")
    confirmed_filters = [
        OrderLog.account_id == account_id,
        *_in_period(confirmed_at, period_start, period_end),
    ]
    if not hasattr(OrderLog, "confirmed_at"):
        confirmed_filters.append(OrderLog.status == "confirmed")
    orders_confirmed = session.query(func.count(distinct(OrderLog.order_id))).filter(
        *confirmed_filters,
    ).scalar() or 0
    refunded_filters = [
        OrderLog.account_id == account_id,
        *_in_period(refunded_at, period_start, period_end),
    ]
    if not hasattr(OrderLog, "refunded_at"):
        refunded_filters.append(OrderLog.status == "refunded")
    orders_refunded = session.query(func.count(distinct(OrderLog.order_id))).filter(
        *refunded_filters,
    ).scalar() or 0

    delivery_rows = session.query(
        func.count(DeliveryLog.id),
        func.coalesce(func.sum(DeliveryLog.items_count), 0),
    ).filter(
        DeliveryLog.account_id == account_id,
        DeliveryLog.status == "success",
        *_in_period(DeliveryLog.created_at, period_start, period_end),
    ).one()

    raises, lots_raised = session.query(
        func.count(RaiseLog.id),
        func.coalesce(func.sum(RaiseLog.lots_raised), 0),
    ).filter(
        RaiseLog.account_id == account_id,
        *_in_period(RaiseLog.created_at, period_start, period_end),
    ).one()

    auto_replies = session.query(func.count(MessageLog.id)).filter(
        MessageLog.account_id == account_id,
        MessageLog.direction == "sent",
        MessageLog.message_type.in_(AUTOMATED_MESSAGE_TYPES),
        *_in_period(MessageLog.created_at, period_start, period_end),
    ).scalar() or 0
    messages_received = session.query(func.count(MessageLog.id)).filter(
        MessageLog.account_id == account_id,
        MessageLog.direction == "received",
        *_in_period(MessageLog.created_at, period_start, period_end),
    ).scalar() or 0
    messages_sent = session.query(func.count(MessageLog.id)).filter(
        MessageLog.account_id == account_id,
        MessageLog.direction == "sent",
        *_in_period(MessageLog.created_at, period_start, period_end),
    ).scalar() or 0
    new_chats = session.query(func.count(ChatLog.id)).filter(
        ChatLog.account_id == account_id,
        *_in_period(ChatLog.created_at, period_start, period_end),
    ).scalar() or 0

    review_period = _in_period(ReviewLog.created_at, period_start, period_end)
    reviews_total = session.query(func.count(distinct(ReviewLog.order_id))).filter(
        ReviewLog.account_id == account_id,
        ReviewLog.stars.between(1, 5),
        *review_period,
    ).scalar() or 0
    reviews_by_stars = {
        stars: session.query(func.count(distinct(ReviewLog.order_id))).filter(
            ReviewLog.account_id == account_id,
            ReviewLog.stars == stars,
            *review_period,
        ).scalar() or 0
        for stars in (5, 4, 3, 2, 1)
    }
    replied_at = getattr(ReviewLog, "replied_at", ReviewLog.created_at)
    review_replies = session.query(func.count(distinct(ReviewLog.order_id))).filter(
        ReviewLog.account_id == account_id,
        ReviewLog.status == "success",
        *_in_period(replied_at, period_start, period_end),
    ).scalar() or 0
    avg_rating_result = session.query(func.avg(ReviewLog.stars)).filter(
        ReviewLog.account_id == account_id,
        ReviewLog.stars.between(1, 5),
        *review_period,
    ).scalar()

    enabled_lot_ids = [
        row[0]
        for row in session.query(AutoDeliveryLotConfig.lot_id).filter(
            AutoDeliveryLotConfig.account_id == account_id,
            AutoDeliveryLotConfig.enabled.is_(True),
        ).all()
    ]
    available_stock_by_lot = dict(session.query(
        AutoDeliveryProduct.lot_id,
        func.count(AutoDeliveryProduct.id),
    ).filter(
        AutoDeliveryProduct.account_id == account_id,
        AutoDeliveryProduct.lot_id.in_(enabled_lot_ids),
        AutoDeliveryProduct.is_delivered.is_(False),
    ).group_by(AutoDeliveryProduct.lot_id).all()) if enabled_lot_ids else {}
    items_remaining = sum(int(count or 0) for count in available_stock_by_lot.values())
    configured_auto_delivery_lots = len(enabled_lot_ids)
    lots_with_low_stock = sum(
        1 for lot_id in enabled_lot_ids
        if int(available_stock_by_lot.get(lot_id, 0)) <= LOW_STOCK_THRESHOLD
    )

    lot_group_key = case(
        (
            OrderLog.lot_id.is_not(None),
            literal("id:") + cast(OrderLog.lot_id, String),
        ),
        else_=literal("name:") + OrderLog.lot_name,
    )
    top_lots_query = session.query(
        lot_group_key.label("lot_key"),
        func.max(OrderLog.lot_id).label("lot_id"),
        func.count(distinct(OrderLog.order_id)).label("sales"),
        func.coalesce(func.sum(OrderLog.amount), 0).label("total"),
    ).filter(
        OrderLog.account_id == account_id,
        *created_period,
    ).group_by(lot_group_key).order_by(
        desc("sales"), desc("total"), lot_group_key.asc()
    ).limit(3)
    top_lots = []
    for lot_key, lot_id, sales, total in top_lots_query:
        if lot_id is None:
            lot_name = str(lot_key).removeprefix("name:")
        else:
            lot_name = session.query(OrderLog.lot_name).filter(
                OrderLog.account_id == account_id,
                OrderLog.lot_id == lot_id,
                *created_period,
            ).order_by(OrderLog.created_at.desc(), OrderLog.id.desc()).limit(1).scalar()
        top_lots.append({
            "id": lot_id,
            "name": lot_name or "Неизвестно",
            "sales": sales,
            "amount": total,
        })

    local_withdrawals = session.query(WithdrawalLog).filter(
        WithdrawalLog.account_id == account_id,
        WithdrawalLog.status == "completed",
        *_in_period(WithdrawalLog.completed_at, period_start, period_end),
    ).all()
    withdrawal_finances = withdrawal_totals(
        fp_account,
        period_start,
        period_end,
        local_withdrawals,
    )

    return {
        "orders_sales": int(sales_count),
        "orders_confirmed": int(orders_confirmed),
        "orders_refunded": int(orders_refunded),
        "withdrawn_amount": withdrawal_finances["withdrawal_amount"],
        "withdrawal_commission": withdrawal_finances["withdrawal_commission"],
        "withdrawal_source": withdrawal_finances["withdrawal_source"],
        "auto_deliveries": int(delivery_rows[0] or 0),
        "raises": int(raises or 0),
        "lots_raised": int(lots_raised or 0),
        "auto_replies": int(auto_replies),
        "review_replies": int(review_replies),
        "messages_received": int(messages_received),
        "messages_sent": int(messages_sent),
        "new_chats": int(new_chats),
        "reviews_total": int(reviews_total),
        "reviews_by_stars": reviews_by_stars,
        "avg_rating": round(float(avg_rating_result), 1) if avg_rating_result else 0,
        "items_delivered": int(delivery_rows[1] or 0),
        "items_remaining": int(items_remaining),
        "configured_auto_delivery_lots": configured_auto_delivery_lots,
        "lots_low_stock": lots_with_low_stock,
        "balance_available": float(balance_available or 0),
        "top_lots": top_lots,
    }
