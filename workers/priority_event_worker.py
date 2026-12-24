from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import time
import uuid

from funpay_api.runner import NewMessageEvent
from services.async_runtime import run_foreground, runtime
from services.vacation_control import (
    vacation_automations_paused,
    wait_for_vacation_resume,
)
from services.reliability_queue import (
    ClaimedEventTask,
    claim_event_tasks,
    deserialize_event,
    mark_event_done,
    mark_event_failed,
    prune_completed_tasks,
    recover_running_tasks,
    register_event_wakeup,
    unregister_event_wakeup,
    update_worker_heartbeat,
)
from workers.event_handlers import handle_event


logger = logging.getLogger("workers.priority_events")


def _concurrency() -> int:
    try:
        value = int(os.getenv("BUYER_EVENT_MAX_CONCURRENCY", "8"))
    except ValueError:
        value = 8
    return max(2, min(value, 32))


async def _wait_for_event_work(stop_event, wakeup: asyncio.Event, delay: float) -> bool:
    deadline = time.monotonic() + delay
    while not stop_event.is_set() and not wakeup.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=min(.25, remaining))
        except asyncio.TimeoutError:
            pass
    return stop_event.is_set()


def _event_stream_lock_key(event, stream_key: str) -> str:
    lane = "message" if isinstance(event, NewMessageEvent) else "order"
    return f"{lane}:{stream_key}"


def _notify_dead_task(bot, user_id: int, account_id: int, task: ClaimedEventTask, error: BaseException) -> None:
    text = (
        "🚨 <b>Заказ или действие покупателя требует проверки</b>\n\n"
        f"Аккаунт: <code>{account_id}</code>\n"
        f"Тип: <code>{task.event_type}</code>\n"
        f"Задача: <code>{task.id}</code>\n"
        f"Попыток: <code>{task.attempts}</code>\n"
        f"Ошибка: <code>{str(error)[:700]}</code>\n\n"
        "Задача сохранена и не потеряна, но автоматический повтор остановлен."
    )
    try:
        bot.send_message(user_id, text, parse_mode="HTML")
    except Exception:
        logger.exception("[%s] Failed to notify about dead task %s", account_id, task.id)


async def priority_event_worker_loop(
    manager,
    account_id: int,
    fp_account,
    user_id: int,
    stop_event: threading.Event,
) -> None:
    worker_id = (
        f"{socket.gethostname()}:{os.getpid()}:{account_id}:"
        f"{uuid.uuid4().hex[:10]}"
    )
    concurrency = _concurrency()
    active: set[asyncio.Task] = set()
    stream_locks: dict[str, asyncio.Lock] = {}
    stream_users: dict[str, int] = {}
    processed_total = 0
    failed_total = 0
    last_heartbeat = 0.0
    last_prune = 0.0
    last_vacation_check = 0.0
    vacation_paused = False
    idle_delay = 0.15
    last_lease_check = 0.0

    recovered = await runtime.run_in_lane(
        "foreground",
        recover_running_tasks,
        account_id,
        "priority worker restarted",
    )
    if recovered:
        logger.warning("[%s] Requeued %s interrupted buyer tasks", account_id, recovered)

    async def process(task: ClaimedEventTask) -> None:
        nonlocal processed_total, failed_total
        event, skip_auto_responses = deserialize_event(task.payload_json)
        # Порядок важен внутри сообщений и внутри заказов, но сообщение не ждёт выдачу.
        lock_key = _event_stream_lock_key(event, task.stream_key)
        stream_lock = stream_locks.setdefault(lock_key, asyncio.Lock())
        stream_users[lock_key] = stream_users.get(lock_key, 0) + 1
        try:
            async with stream_lock:
                if not isinstance(event, NewMessageEvent):
                    if not await wait_for_vacation_resume(
                        account_id,
                        stop_event=stop_event,
                    ):
                        return
                await run_foreground(
                    account_id,
                    handle_event,
                    manager.bot,
                    account_id,
                    user_id,
                    fp_account,
                    event,
                    skip_auto_responses,
                    operation=f"event:{task.event_type}:{task.id}",
                )
                marked = await runtime.run_in_lane(
                    "foreground", mark_event_done, task.id, worker_id
                )
                if marked:
                    processed_total += 1
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            failed_total += 1
            status = await runtime.run_in_lane(
                "foreground", mark_event_failed, task.id, worker_id, error
            )
            logger.exception(
                "[%s] Durable event %s failed (%s): %s",
                account_id,
                task.id,
                status,
                error,
            )
            if status == "dead":
                await run_foreground(
                    account_id,
                    _notify_dead_task,
                    manager.bot,
                    user_id,
                    account_id,
                    task,
                    error,
                    operation=f"dead-task-alert:{task.id}",
                )
        finally:
            remaining = stream_users.get(lock_key, 1) - 1
            if remaining <= 0:
                stream_users.pop(lock_key, None)
                stream_locks.pop(lock_key, None)
            else:
                stream_users[lock_key] = remaining

    logger.info(
        "[%s] Priority event worker started: id=%s concurrency=%s",
        account_id,
        worker_id,
        concurrency,
    )
    wakeup = asyncio.Event()
    event_loop = asyncio.get_running_loop()

    def notify_work() -> None:
        event_loop.call_soon_threadsafe(wakeup.set)

    register_event_wakeup(account_id, notify_work)
    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if now - last_heartbeat >= 5.0:
                await runtime.run_in_lane(
                    "foreground",
                    update_worker_heartbeat,
                    account_id,
                    "priority_events",
                    worker_id,
                    state="running",
                    processed_total=processed_total,
                    failed_total=failed_total,
                )
                last_heartbeat = now
            if now - last_prune >= 86400:
                await runtime.run_in_lane("background", prune_completed_tasks, 30)
                last_prune = now
            if now - last_vacation_check >= 1.0:
                vacation_paused = await asyncio.to_thread(
                    vacation_automations_paused,
                    account_id,
                )
                last_vacation_check = now

            available = concurrency - len(active)
            if available > 0:
                # Сбрасываем до запроса: новые записи не потеряются.
                wakeup.clear()
                recover_expired = now - last_lease_check >= 30.0
                claimed = await runtime.run_in_lane(
                    "foreground",
                    claim_event_tasks,
                    account_id,
                    worker_id,
                    limit=available,
                    event_types=("NewMessageEvent",) if vacation_paused else None,
                    recover_expired=recover_expired,
                )
                if recover_expired:
                    last_lease_check = now
                for item in claimed:
                    task = asyncio.create_task(process(item))
                    active.add(task)
                    task.add_done_callback(active.discard)
                idle_delay = 0.15 if claimed else min(5.0, idle_delay * 2)

            if active:
                done, _ = await asyncio.wait(
                    active,
                    timeout=0.15,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
            elif await _wait_for_event_work(stop_event, wakeup, idle_delay):
                break
    finally:
        unregister_event_wakeup(account_id, notify_work)
        if active:
            logger.info("[%s] Waiting for %s buyer tasks", account_id, len(active))
            await asyncio.gather(*tuple(active), return_exceptions=True)
        try:
            await runtime.run_in_lane(
                "foreground",
                update_worker_heartbeat,
                account_id,
                "priority_events",
                worker_id,
                state="stopped",
                processed_total=processed_total,
                failed_total=failed_total,
            )
        except Exception:
            pass
        logger.info("[%s] Priority event worker stopped", account_id)
