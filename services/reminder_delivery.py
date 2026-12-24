from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database.models import OrderReminderLog


_FINAL_OR_UNKNOWN = {"pending", "success", "unknown"}


async def reserve_reminder(
    session,
    *,
    account_id: int,
    order_id: str,
    buyer: str,
    reminder_type: str,
) -> OrderReminderLog | None:
    result = await session.execute(
        select(OrderReminderLog).where(
            OrderReminderLog.account_id == account_id,
            OrderReminderLog.order_id == order_id,
        )
    )
    log = result.scalar_one_or_none()
    if log and log.status in _FINAL_OR_UNKNOWN:
        return None

    log = log or OrderReminderLog(
        account_id=account_id,
        order_id=order_id,
        buyer=buyer,
        reminder_type=reminder_type,
    )
    log.buyer = buyer
    log.reminder_type = reminder_type
    log.status = "pending"
    log.message_text = None
    log.error_message = None
    session.add(log)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    return log


def reserve_reminder_sync(
    session,
    *,
    account_id: int,
    order_id: str,
    buyer: str,
    reminder_type: str,
) -> OrderReminderLog | None:
    log = session.query(OrderReminderLog).filter_by(
        account_id=account_id,
        order_id=order_id,
    ).first()
    if log and log.status in _FINAL_OR_UNKNOWN:
        return None

    log = log or OrderReminderLog(
        account_id=account_id,
        order_id=order_id,
        buyer=buyer,
        reminder_type=reminder_type,
    )
    log.buyer = buyer
    log.reminder_type = reminder_type
    log.status = "pending"
    log.message_text = None
    log.error_message = None
    session.add(log)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return None
    return log


async def finish_reminder(
    session,
    log: OrderReminderLog,
    *,
    status: str,
    message_text: str | None = None,
    error_message: str | None = None,
) -> None:
    log.status = status
    log.message_text = message_text
    log.error_message = error_message
    session.add(log)
    await session.commit()


def finish_reminder_sync(
    session,
    log: OrderReminderLog,
    *,
    status: str,
    message_text: str | None = None,
    error_message: str | None = None,
) -> None:
    log.status = status
    log.message_text = message_text
    log.error_message = error_message
    session.add(log)
    session.commit()
