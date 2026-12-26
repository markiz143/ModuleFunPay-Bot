import asyncio
import logging
import threading
from datetime import datetime, time, timedelta, timezone

from database.models import (
    AccountSettings, WorkerState,
)
from database.session import get_session_sync
from services.async_runtime import runtime, sleep_or_stop
from services.daily_report_service import collect_daily_report_stats
from services.status_service import sync_scheduled_status_timestamp
from services.timezone_defaults import timezone_for_settings
from workers.notification_sender import deliver_notification_confirmed
from workers.notification_formatter import format_daily_report_notification

logger = logging.getLogger("workers.scheduled")

CHECK_INTERVAL = 60


async def scheduled_loop(manager, stop_event: threading.Event):
    logger.info("ScheduledWorker запущен")

    try:
        while not stop_event.is_set():
            if await sleep_or_stop(stop_event, CHECK_INTERVAL):
                break

            from workers.event_handlers import _now_msk
            now = _now_msk()
            current_time_str = now.strftime("%H:%M")

            account_workers = list(manager._account_workers.items())

            for account_id, worker in account_workers:
                if stop_event.is_set():
                    break

                try:
                    await asyncio.to_thread(
                        sync_scheduled_status_timestamp,
                        account_id,
                    )
                except Exception as e:
                    logger.error(
                        f"[{account_id}] Ошибка фиксации смены статуса: {e}"
                    )

                user_id = worker.get("user_id")
                fp_account = worker.get("fp_account")
                if not user_id or not fp_account:
                    continue

                try:
                    await asyncio.to_thread(
                        _check_daily_report,
                        manager.bot, account_id, user_id, fp_account,
                        current_time_str, now,
                    )
                except Exception as e:
                    logger.error(f"[{account_id}] Ошибка scheduled задачи: {e}")
    finally:
        logger.info("ScheduledWorker остановлен")


def _check_daily_report(
    bot, account_id: int, user_id: int, fp_account, current_time: str, now: datetime
):
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings or not settings.notify_daily_report:
            logger.debug(f"[{account_id}] Дневной отчёт выключен или настройки не найдены")
            return

        account_timezone = timezone_for_settings(settings)
        now_utc = (
            now.replace(tzinfo=timezone.utc)
            if now.tzinfo is None
            else now.astimezone(timezone.utc)
        )
        now_account = now_utc.astimezone(account_timezone)
        local_day = now_account.date()
        balance = float(fp_account.total_balance or 0)

        state = (
            session.query(WorkerState)
            .filter_by(account_id=account_id)
            .with_for_update()
            .first()
        )
        if not state:
            state = WorkerState(account_id=account_id)
            session.add(state)
            session.flush()

        if state.balance_start_date != local_day:
            state.balance_start_date = local_day
            state.balance_start_of_day = balance
            session.commit()

        report_time = settings.daily_report_time or "23:00"
        try:
            report_hour, report_minute = map(int, report_time.split(":"))
            configured_time = time(report_hour, report_minute)
        except (TypeError, ValueError):
            configured_time = time(23, 0)
        if now_account.time().replace(tzinfo=None) < configured_time:
            return

        if state.last_daily_report:
            last_report = state.last_daily_report
            if last_report.tzinfo is None:
                last_report = last_report.replace(tzinfo=timezone.utc)
            if last_report.astimezone(account_timezone).date() == local_day:
                return
        if state.daily_report_pending_date == local_day:
            pending_at = state.daily_report_pending_at
            if pending_at is not None:
                if pending_at.tzinfo is None:
                    pending_at = pending_at.replace(tzinfo=timezone.utc)
                if now_utc - pending_at < timedelta(minutes=5):
                    return

        # Отметка сохраняется до отправки: второй процесс не отправит тот же отчёт.
        state.daily_report_pending_date = local_day
        state.daily_report_pending_at = now_utc
        session.commit()

        delivered = False
        try:
            logger.info(f"[{account_id}] Начинаем сбор статистики для дневного отчёта...")
            today_start = datetime.combine(
                local_day,
                time.min,
                tzinfo=account_timezone,
            ).astimezone(timezone.utc)
            tomorrow_start = datetime.combine(
                local_day + timedelta(days=1),
                time.min,
                tzinfo=account_timezone,
            ).astimezone(timezone.utc)
            try:
                fp_account.get()
                balance = float(fp_account.total_balance or 0)
            except Exception as error:
                logger.warning("[%s] Баланс для отчёта не обновлён: %s", account_id, type(error).__name__)
            stats = collect_daily_report_stats(
                session,
                account_id,
                today_start,
                tomorrow_start,
                balance_available=balance,
                fp_account=fp_account,
            )
            text_detailed, kb_detailed = format_daily_report_notification(
                account_name=fp_account.username,
                date_str=now_account.strftime('%d.%m.%Y'),
                stats=stats,
                settings=settings,
            )
            delivered = bool(
                runtime.submit(
                    deliver_notification_confirmed(
                        bot,
                        user_id,
                        account_id,
                        "daily_report",
                        text_detailed,
                        text_detailed,
                        kb_detailed,
                        kb_detailed,
                        suppressed_is_success=False,
                    )
                ).result(timeout=45)
            )
        except Exception:
            logger.exception(
                "[%s] Не удалось собрать или доставить дневной отчёт",
                account_id,
            )
        finally:
            # После сбоя снимаем отметку, чтобы повторить сегодня.
            session.rollback()
            final_state = (
                session.query(WorkerState)
                .filter_by(account_id=account_id)
                .with_for_update()
                .first()
            )
            if final_state and final_state.daily_report_pending_date == local_day:
                if delivered:
                    final_state.last_daily_report = now_utc
                final_state.daily_report_pending_date = None
                final_state.daily_report_pending_at = None
                session.commit()

        if delivered:
            logger.info(f"[{account_id}] Дневной отчёт доставлен")
        else:
            logger.warning(f"[{account_id}] Дневной отчёт не доставлен")
