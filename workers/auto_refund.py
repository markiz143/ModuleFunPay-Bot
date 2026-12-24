import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from database.models import (
    PendingAutoRefund, AutoRefundLog, AccountSettings,
    FunPayAccount, AccountStatus,
)
from database.session import get_session
from services.encryption_service import get_encryption_service
from services.async_runtime import sleep_or_stop
from services.redis_locks import redis_lock_async
from funpay_api.account import Account, parse_proxy
from funpay_api.account_async import AsyncAccount

logger = logging.getLogger("workers.auto_refund")

POLL_INTERVAL_SECONDS = 30
MAX_RETRY_ATTEMPTS = 5


def _schedule_retry(item: PendingAutoRefund, error: str) -> None:
    item.attempt_count = int(item.attempt_count or 0) + 1
    item.last_error = error
    if item.attempt_count >= MAX_RETRY_ATTEMPTS:
        item.status = "failed"
        return

    delay_seconds = min(15 * (2 ** (item.attempt_count - 1)), 300)
    item.status = "pending"
    item.scheduled_at = datetime.now(timezone.utc) + timedelta(
        seconds=delay_seconds
    )


async def auto_refund_loop(worker_manager, stop_event: threading.Event) -> None:
    logger.info("Auto-refund worker started (async)")
    try:
        while not stop_event.is_set():
            try:
                await _process_pending_refunds(worker_manager)
            except Exception as e:
                logger.error(f"Auto-refund worker error: {e}", exc_info=True)

            stopped = await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS)
            if stopped:
                break
    finally:
        logger.info("Auto-refund worker stopped")


async def _process_pending_refunds(worker_manager) -> None:
    now = datetime.now(timezone.utc)

    async with get_session() as session:
        result = await session.execute(
            select(PendingAutoRefund).where(
                PendingAutoRefund.status == "pending",
                PendingAutoRefund.scheduled_at <= now,
            )
        )
        pending = list(result.scalars().all())

        if not pending:
            return

        logger.info(f"Found {len(pending)} pending auto-refunds to process")

        for item in pending:
            # Две копии не должны вернуть деньги по одному заказу.
            async with redis_lock_async(f"refund:{item.order_id}", ttl=120) as acquired:
                if not acquired:
                    logger.debug(f"refund #{item.order_id}: lock занят, skip")
                    continue
                try:
                    await _execute_auto_refund(worker_manager, item, session)
                except Exception as e:
                    logger.error(
                        f"Error processing auto-refund for order #{item.order_id}: {e}",
                        exc_info=True,
                    )
                    # FunPay мог уже принять возврат: автоматически не повторяем.
                    item.status = "unknown"
                    item.last_error = (
                        "Результат операции требует ручной проверки."
                    )
                    session.add(AutoRefundLog(
                        account_id=item.account_id,
                        order_id=item.order_id,
                        buyer=item.buyer,
                        stars=item.stars,
                        amount=item.amount,
                        lot_id=item.lot_id,
                        lot_name=item.lot_name,
                        refund_status="error",
                        error_message=(
                            "Результат операции требует ручной проверки."
                        ),
                    ))

        await session.commit()


async def _execute_auto_refund(worker_manager, item: PendingAutoRefund, session) -> None:
    account = (await session.execute(
        select(FunPayAccount).where(FunPayAccount.id == item.account_id)
    )).scalar_one_or_none()
    if not account or account.status != AccountStatus.ACTIVE:
        _schedule_retry(item, "Аккаунт временно недоступен.")
        logger.warning(
            f"[{item.account_id}] Account not active, retrying "
            f"auto-refund #{item.order_id}"
        )
        return

    settings = (await session.execute(
        select(AccountSettings).where(AccountSettings.account_id == item.account_id)
    )).scalar_one_or_none()
    if not settings or not settings.auto_refund_enabled:
        item.status = "cancelled"
        logger.info(f"[{item.account_id}] Auto-refund disabled, cancelling #{item.order_id}")
        return
    if item.stars > settings.auto_refund_stars_threshold:
        item.status = "cancelled"
        logger.info(
            f"[{item.account_id}] Auto-refund threshold changed, "
            f"cancelling #{item.order_id}"
        )
        return
    if (
        settings.auto_refund_max_amount > 0
        and item.amount > settings.auto_refund_max_amount
    ):
        item.status = "cancelled"
        logger.info(
            f"[{item.account_id}] Auto-refund amount limit changed, "
            f"cancelling #{item.order_id}"
        )
        return

    enc = get_encryption_service()
    golden_key = enc.decrypt(account.golden_key_encrypted)
    proxy = None
    if account.proxy_encrypted:
        try:
            proxy_str = enc.decrypt(account.proxy_encrypted)
            proxy = parse_proxy(proxy_str)
        except Exception:
            pass

    sync_account = Account(golden_key, proxy=proxy)
    aacc = AsyncAccount(sync_account)
    try:
        await aacc.get()
    except Exception as e:
        _schedule_retry(item, "Не удалось подключиться к аккаунту.")
        logger.error(f"[{item.account_id}] Failed to init FunPay account for auto-refund: {e}")
        if item.status == "failed":
            session.add(AutoRefundLog(
                account_id=item.account_id,
                order_id=item.order_id,
                buyer=item.buyer,
                stars=item.stars,
                amount=item.amount,
                lot_id=item.lot_id,
                lot_name=item.lot_name,
                refund_status="error",
                error_message="Не удалось подключиться к аккаунту.",
            ))
        return

    try:
        order_details = await aacc.get_order_details(item.order_id)
        if order_details.get("status") == "refunded":
            item.status = "completed"
            item.last_error = None
            existing_log = (await session.execute(
                select(AutoRefundLog).where(
                    AutoRefundLog.account_id == item.account_id,
                    AutoRefundLog.order_id == item.order_id,
                    AutoRefundLog.refund_status == "success",
                )
            )).scalar_one_or_none()
            if not existing_log:
                session.add(AutoRefundLog(
                    account_id=item.account_id,
                    order_id=item.order_id,
                    buyer=item.buyer,
                    stars=item.stars,
                    amount=item.amount,
                    lot_id=item.lot_id,
                    lot_name=item.lot_name,
                    refund_status="success",
                ))
            logger.info(f"[{item.account_id}] Order #{item.order_id} already refunded, skipping")
            return
    except Exception as e:
        logger.warning(f"[{item.account_id}] Could not recheck order #{item.order_id}: {e}")
        _schedule_retry(item, "Не удалось проверить состояние заказа.")
        return

    refund_ok = False
    review_deleted = False
    message_sent = False
    operation_errors: list[str] = []

    try:
        await aacc.refund(item.order_id)
        refund_ok = True
        logger.info(f"[{item.account_id}] Auto-refund successful: #{item.order_id}")
    except Exception as e:
        logger.error(f"[{item.account_id}] Refund failed #{item.order_id}: {e}")
        item.status = "unknown"
        item.last_error = "Результат возврата требует ручной проверки."
        session.add(AutoRefundLog(
            account_id=item.account_id,
            order_id=item.order_id,
            buyer=item.buyer,
            stars=item.stars,
            amount=item.amount,
            lot_id=item.lot_id,
            lot_name=item.lot_name,
            refund_status="error",
            error_message="Результат возврата требует ручной проверки.",
        ))
        return

    if refund_ok and settings.auto_refund_delete_review:
        try:
            await aacc.delete_review(item.order_id)
            review_deleted = True
            logger.info(f"[{item.account_id}] Review deleted: #{item.order_id}")
        except Exception as e:
            logger.warning(f"[{item.account_id}] Review delete failed #{item.order_id}: {e}")
            operation_errors.append("Не удалось удалить отзыв.")

    if refund_ok and settings.auto_refund_message_enabled and (
        settings.auto_refund_message_template
        or getattr(settings, "auto_refund_message_image_id", None)
    ) and item.chat_id:
        try:
            from workers.event_handlers import (
                _apply_template_vars,
                _send_template_message,
            )
            if settings.auto_refund_message_template:
                message_text = _apply_template_vars(settings.auto_refund_message_template, {
                    "username": item.buyer,
                    "order_id": item.order_id,
                    "order_title": item.lot_name,
                    "amount": str(item.amount),
                    "stars": str(item.stars),
                }, sync_account, tz_offset=getattr(settings, "timezone_offset", 3.0))
                await asyncio.to_thread(
                    _send_template_message,
                    sync_account,
                    item.chat_id,
                    message_text,
                )
            if getattr(settings, "auto_refund_message_image_id", None):
                await aacc.send_image(item.chat_id, settings.auto_refund_message_image_id)
            message_sent = True
            logger.info(f"[{item.account_id}] Auto-refund message sent to {item.buyer}")
        except Exception as e:
            logger.warning(f"[{item.account_id}] Auto-refund message failed #{item.order_id}: {e}")
            operation_errors.append("Не удалось отправить сообщение покупателю.")

    item.status = "completed"
    item.last_error = None
    session.add(AutoRefundLog(
        account_id=item.account_id,
        order_id=item.order_id,
        buyer=item.buyer,
        stars=item.stars,
        amount=item.amount,
        lot_id=item.lot_id,
        lot_name=item.lot_name,
        refund_status="success" if refund_ok else "error",
        review_deleted=review_deleted,
        message_sent=message_sent,
        error_message="; ".join(operation_errors) or None,
    ))

    if worker_manager.bot and settings.notify_auto_refund:
        try:
            from workers.notification_formatter import format_auto_refund_notification
            from workers.notification_sender import send_notification

            text_d, kb_d = format_auto_refund_notification(
                account_name=account.username,
                order_id=item.order_id,
                lot_name=item.lot_name,
                buyer=item.buyer,
                stars=item.stars,
                amount=item.amount,
                refund_ok=refund_ok,
                review_deleted=review_deleted,
                message_sent=message_sent,
                is_brief=False,
                user_id=item.user_id,
            )
            text_b, kb_b = format_auto_refund_notification(
                account_name=account.username,
                order_id=item.order_id,
                lot_name=item.lot_name,
                buyer=item.buyer,
                stars=item.stars,
                amount=item.amount,
                refund_ok=refund_ok,
                review_deleted=review_deleted,
                message_sent=message_sent,
                is_brief=True,
                user_id=item.user_id,
            )
            await send_notification(
                worker_manager.bot, item.user_id, item.account_id,
                "auto_refund", text_d, text_b, kb_d, kb_b,
            )
        except Exception as e:
            logger.error(f"[{item.account_id}] Auto-refund notification error: {e}")
