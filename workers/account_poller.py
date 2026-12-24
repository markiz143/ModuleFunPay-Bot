from plugin_platform import registry
from datetime import datetime, timedelta, timezone
from functools import partial
import asyncio
import logging
import threading
import time

from funpay_api.account import Account
from funpay_api.runner import Runner
from services.async_runtime import run_background, run_foreground, sleep_or_stop
from services.reliability_queue import persist_polled_events
from workers.account_health import (
    is_definitive_account_error,
    is_self_healing_error,
    mark_account_available,
)

DEFINITIVE_DOWN_AFTER_ERRORS = 2
ACCOUNT_DOWN_AFTER_ERRORS = 4
BENIGN_DOWN_AFTER_ERRORS = 10

logger = logging.getLogger("workers.poller")

SAVE_INTERVAL = 10
SHORT_BREAK = timedelta(minutes=30)


def _has_durable_order_checkpoint(worker_state: dict | None) -> bool:
    if not worker_state:
        return False
    return bool(
        worker_state.get("last_order_tag")
        or worker_state.get("known_order_ids")
    )


def _after_short_break(worker_state: dict | None) -> bool:
    state = worker_state or {}
    polled_at = state.get("polled_at")
    if polled_at is None or not state.get("chat_last_msg"):
        return False
    if polled_at.tzinfo is None:
        polled_at = polled_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - polled_at <= SHORT_BREAK


async def account_poller_loop(
    manager,
    account_id: int,
    fp_account: Account,
    user_id: int,
    worker_state: dict,
    stop_event: threading.Event,
):
    logger.info(f"[{account_id}] Poller запущен для {fp_account.username}")

    runner = Runner(fp_account, poll_delay=6.0)

    def update_manual_action(chat_id=None, chat_name=None):
        try:
            from database.models import WorkerState
            from database.session import get_session_sync
            from workers.event_handlers import _now_msk

            with get_session_sync() as session:
                state = session.query(WorkerState).filter_by(account_id=account_id).first()
                if not state:
                    state = WorkerState(account_id=account_id)
                    session.add(state)
                state.last_manual_action_at = _now_msk()
                session.commit()
                logger.info(f"[{account_id}] Обновлено время последнего ручного действия")
        except Exception as e:
            logger.error(f"[{account_id}] Ошибка обновления last_manual_action: {e}")

        if chat_id is not None:
            registry.seller_wrote(account_id, chat_id, chat_name)

    runner.set_manual_action_callback(update_manual_action)

    if worker_state:
        runner.restore_state(
            last_msg_tag=worker_state.get("last_chat_tag"),
            last_order_tag=worker_state.get("last_order_tag"),
            known_order_ids=worker_state.get("known_order_ids"),
            chat_last_msg=worker_state.get("chat_last_msg"),
        )

    from workers.event_handlers import (
        _mark_chat_greeted,
        get_greeted_chats,
        init_greeted_chats,
        retry_pending_feedback_details,
    )

    consecutive_errors = 0
    temporary_outage_reported = False
    greeted_initialized = False
    is_initial_sync = True
    resume_paid_orders_from_checkpoint = _has_durable_order_checkpoint(worker_state)
    after_short_break = _after_short_break(worker_state)
    save_counter = 0
    feedback_retry_due_at = 0.0
    feedback_retry_task: asyncio.Task | None = None
    vacation_lot_check_due_at = 0.0

    async def run_feedback_retry() -> None:
        try:
            await run_background(
                account_id,
                retry_pending_feedback_details,
                manager.bot,
                account_id,
                user_id,
                fp_account,
                stop_event=stop_event,
            )
        except Exception as error:
            logger.warning(
                f"[{account_id}] Ошибка повторной обработки отзыва: {error}"
            )

    saved_greeted = worker_state.get("greeted_chat_ids", []) if worker_state else []
    if saved_greeted:
        init_greeted_chats(account_id, saved_greeted)
        greeted_initialized = True
        logger.info(f"[{account_id}] Кэш приветствий восстановлен: {len(saved_greeted)} чатов")

    try:
        while not stop_event.is_set():
            try:
                poll_started = time.monotonic()
                events = await run_foreground(
                    account_id,
                    runner.poll,
                    operation="funpay-poll",
                )
                poll_elapsed = time.monotonic() - poll_started
                if poll_elapsed >= 10:
                    logger.warning(
                        "[%s] Slow FunPay poll: %.3fs, events=%s",
                        account_id, poll_elapsed, len(events),
                    )
                if temporary_outage_reported:
                    await run_foreground(
                        account_id,
                        partial(
                            mark_account_available,
                            account_id,
                            bot=manager.bot,
                            user_id=user_id,
                            account_name=getattr(fp_account, "username", None),
                        ),
                        operation="mark-account-recovered",
                    )
                    logger.info(
                        "[%s] FunPay снова доступен, poller продолжил работу",
                        account_id,
                    )
                    temporary_outage_reported = False
                consecutive_errors = 0

                if not greeted_initialized:
                    existing_chat_ids = list(runner._chat_last_msg.keys())
                    init_greeted_chats(account_id, existing_chat_ids)
                    logger.info(
                        f"[{account_id}] Кэш приветствий: {len(existing_chat_ids)} существующих чатов"
                    )
                    greeted_initialized = True

                for cid in runner._chat_last_msg:
                    _mark_chat_greeted(account_id, cid)

                # События и курсор сохраняются одной транзакцией: при перезапуске ничего не теряется.
                save_counter += 1
                if events or save_counter >= SAVE_INTERVAL:
                    state = runner.get_state()
                    state["greeted_chat_ids"] = get_greeted_chats(account_id)
                    inserted = await run_foreground(
                        account_id,
                        persist_polled_events,
                        account_id,
                        state,
                        events,
                        skip_auto_responses=is_initial_sync,
                        resume_paid_orders_from_checkpoint=(
                            is_initial_sync and resume_paid_orders_from_checkpoint
                        ),
                        after_short_break=is_initial_sync and after_short_break,
                        answered_messages=frozenset(runner.answered_messages),
                        operation="persist-runner-events",
                    )
                    save_counter = 0
                    if inserted:
                        logger.info(
                            "[%s] Сохранено новых событий в приоритетную очередь: %s",
                            account_id,
                            inserted,
                        )

                if is_initial_sync:
                    is_initial_sync = False
                    logger.info(f"[{account_id}] Начальная синхронизация завершена, автоответы активированы")

                now = asyncio.get_running_loop().time()
                if now >= vacation_lot_check_due_at:
                    from services.vacation_control import enforce_vacation_lot_state

                    try:
                        await run_foreground(
                            account_id,
                            enforce_vacation_lot_state,
                            account_id,
                            fp_account,
                            operation="vacation-lot-enforce",
                        )
                    except Exception as error:
                        logger.warning(
                            "[%s] Ошибка контроля лотов во время отпуска: %s",
                            account_id,
                            error,
                        )
                    vacation_lot_check_due_at = now + 60.0

                now = asyncio.get_running_loop().time()
                if now >= feedback_retry_due_at:
                    if feedback_retry_task is None or feedback_retry_task.done():
                        feedback_retry_task = asyncio.create_task(run_feedback_retry())
                        feedback_retry_due_at = now + 300.0

            except Exception as e:
                consecutive_errors += 1
                logger.error(f"[{account_id}] Ошибка опроса (попытка {consecutive_errors}): {e}")

                definitive = is_definitive_account_error(e)
                threshold = (
                    DEFINITIVE_DOWN_AFTER_ERRORS if definitive
                    else BENIGN_DOWN_AFTER_ERRORS if is_self_healing_error(e)
                    else ACCOUNT_DOWN_AFTER_ERRORS
                )
                if consecutive_errors >= threshold:
                    if definitive:
                        logger.error(
                            "[%s] Неустранимая ошибка аккаунта, poller остановлен",
                            account_id,
                        )
                        stop_event.set()
                        await run_foreground(
                            account_id,
                            _mark_account_down,
                            account_id,
                            fp_account,
                            manager.bot,
                            user_id,
                            e,
                            workers_stopped=True,
                            operation="mark-account-down",
                        )
                        break

                    if not temporary_outage_reported:
                        await run_foreground(
                            account_id,
                            _mark_account_down,
                            account_id,
                            fp_account,
                            manager.bot,
                            user_id,
                            e,
                            workers_stopped=False,
                            operation="mark-account-temporarily-unavailable",
                        )
                        temporary_outage_reported = True
                    logger.warning(
                        "[%s] FunPay временно недоступен после %s попыток; "
                        "poller остаётся запущенным и продолжит проверку",
                        account_id,
                        consecutive_errors,
                    )

                delay = min(60, 5 * consecutive_errors)
                if await sleep_or_stop(stop_event, delay):
                    break
                continue

            if await sleep_or_stop(stop_event, runner.poll_delay):
                break

        try:
            state = runner.get_state()
            state["greeted_chat_ids"] = get_greeted_chats(account_id)
            await run_foreground(
                account_id,
                persist_polled_events,
                account_id,
                state,
                (),
                skip_auto_responses=False,
                operation="final-runner-checkpoint",
            )
        except Exception:
            pass
    finally:
        if feedback_retry_task is not None:
            await asyncio.gather(feedback_retry_task, return_exceptions=True)
        logger.info(f"[{account_id}] Poller остановлен")


def _mark_account_down(
    account_id: int,
    fp_account,
    bot,
    user_id: int,
    error: Exception,
    *,
    workers_stopped: bool = True,
):
    from workers.account_health import mark_account_unavailable

    account_name = getattr(fp_account, "username", None) or f"account_{account_id}"
    mark_account_unavailable(
        account_id=account_id,
        user_id=user_id,
        account_name=account_name,
        bot=bot,
        error=error,
        workers_stopped=workers_stopped,
    )
