import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from funpay_api.account import Account
from funpay_api.account_async import AsyncAccount
from database.models import AccountSettings
from database.session import get_session
from services.async_runtime import sleep_or_stop
from services.reminder_delivery import finish_reminder, reserve_reminder
from services.reminder_templates import render_reminder_template
from database.default_messages import DEFAULT_REMINDER_TEMPLATE
from workers.notification_sender import send_notification, get_user_id_for_account
from workers.notification_formatter import format_reminder_sent_notification

logger = logging.getLogger("workers.order_reminder")

POLL_INTERVAL_SECONDS = 60


async def _get_all_paid_orders(
    account: AsyncAccount,
    stop_event: threading.Event,
    page_size: int = 100,
) -> list[dict]:
    orders: list[dict] = []
    seen_ids: set[str] = set()
    start = 0

    while not stop_event.is_set():
        page = await account.get_sales(
            state="paid",
            start=start,
            max_count=page_size,
        )
        if not page:
            break

        added = 0
        for order in page:
            order_id = str(order.get("order_id") or "")
            if not order_id or order_id in seen_ids:
                continue
            seen_ids.add(order_id)
            orders.append(order)
            added += 1

        if len(page) < page_size or added == 0:
            break
        start += page_size

    return orders


async def order_reminder_loop(
    manager,
    account_id: int,
    fp_account: Account,
    user_id: int,
    stop_event: threading.Event,
):
    logger.info(f"[{account_id}] OrderReminder запущен для {fp_account.username}")
    aacc = AsyncAccount(fp_account)

    try:
        while not stop_event.is_set():
            try:
                async with get_session() as session:
                    result = await session.execute(
                        select(AccountSettings).where(AccountSettings.account_id == account_id)
                    )
                    settings = result.scalar_one_or_none()
                    enabled = bool(settings and settings.reminder_enabled)
                    if enabled:
                        reminder_delay_minutes = settings.reminder_delay
                        reminder_template = (
                            settings.reminder_template or DEFAULT_REMINDER_TEMPLATE
                        )
                        timezone_offset = settings.timezone_offset

                if not enabled:
                    if await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS):
                        break
                    continue

                try:
                    orders = await _get_all_paid_orders(aacc, stop_event)
                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка получения заказов: {e}")
                    if await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS):
                        break
                    continue

                if not orders:
                    if await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS):
                        break
                    continue

                sent_reminders = []
                now_utc = datetime.now(timezone.utc)

                async with get_session() as session:
                    for order in orders:
                        if stop_event.is_set():
                            break

                        order_id = order.get("order_id")
                        buyer = order.get("buyer", "")
                        message_text = None
                        reminder_log = None
                        try:
                            order_date = order.get("parsed_date")
                            if not order_date:
                                continue
                            if order_date.tzinfo is None:
                                order_date = order_date.replace(
                                    tzinfo=timezone.utc
                                )
                            else:
                                order_date = order_date.astimezone(
                                    timezone.utc
                                )

                            time_passed = now_utc - order_date
                            if time_passed < timedelta(minutes=reminder_delay_minutes):
                                continue

                            reminder_log = await reserve_reminder(
                                session,
                                account_id=account_id,
                                order_id=order_id,
                                buyer=buyer,
                                reminder_type="auto",
                            )
                            if reminder_log is None:
                                continue

                            try:
                                order_details = await aacc.get_order_details(order_id)
                                chat_id = order_details.get("chat_id")
                                if not chat_id:
                                    logger.warning(f"[{account_id}] Нет chat_id для заказа {order_id}")
                                    await finish_reminder(
                                        session,
                                        reminder_log,
                                        status="error",
                                        error_message="У заказа не найден чат покупателя.",
                                    )
                                    continue
                            except Exception as e:
                                logger.error(f"[{account_id}] Ошибка получения деталей заказа {order_id}: {e}")
                                await finish_reminder(
                                    session,
                                    reminder_log,
                                    status="error",
                                    error_message=(
                                        "Не удалось получить детали заказа."
                                    ),
                                )
                                continue

                            message_text = render_reminder_template(
                                reminder_template,
                                order,
                                order_details,
                                seller_name=fp_account.username or "",
                                timezone_offset=timezone_offset,
                            )
                            await aacc.send_message(chat_id, message_text, is_bot=True)

                            await finish_reminder(
                                session,
                                reminder_log,
                                status="success",
                                message_text=message_text,
                            )
                            sent_reminders.append({
                                "order_id": order_id,
                                "buyer": buyer,
                            })

                            logger.info(f"[{account_id}] Отправлено напоминание для заказа {order_id}")

                            await asyncio.sleep(1)

                        except Exception as e:
                            logger.error(f"[{account_id}] Ошибка отправки напоминания для заказа {order_id}: {e}")
                            if reminder_log is not None:
                                await finish_reminder(
                                    session,
                                    reminder_log,
                                    status="unknown",
                                    message_text=message_text,
                                    error_message=(
                                        "Не удалось подтвердить результат "
                                        "отправки."
                                    ),
                                )
                            continue

                if sent_reminders and manager and manager.bot:
                    try:
                        telegram_user_id = get_user_id_for_account(account_id)
                        if telegram_user_id:
                            text_detailed, text_brief, kb_detailed, kb_brief = format_reminder_sent_notification(
                                account_id=account_id,
                                account_name=fp_account.username,
                                reminders=sent_reminders,
                            )
                            await send_notification(
                                manager.bot,
                                telegram_user_id,
                                account_id,
                                "reminder_sent",
                                text_detailed,
                                text_brief,
                                kb_detailed,
                                kb_brief,
                            )
                    except Exception as e:
                        logger.error(f"[{account_id}] Ошибка отправки уведомления в Telegram: {e}")

                if await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS):
                    break

            except Exception as e:
                logger.error(f"[{account_id}] Ошибка в цикле напоминаний: {e}")
                if await sleep_or_stop(stop_event, POLL_INTERVAL_SECONDS):
                    break
    finally:
        logger.info(f"[{account_id}] OrderReminder остановлен")
