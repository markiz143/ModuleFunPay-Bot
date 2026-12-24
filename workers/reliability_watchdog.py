from __future__ import annotations

import asyncio
import logging
import os
import time

from services.async_runtime import runtime, sleep_or_stop
from services.reliability_queue import queue_metrics

logger = logging.getLogger("workers.reliability_watchdog")


async def reliability_watchdog_loop(
    manager,
    account_id: int,
    user_id: int,
    stop_event,
    priority_future,
    poller_future,
) -> None:
    if os.getenv("RELIABILITY_WATCHDOG_ENABLED", "1").strip().lower() in {
        "0", "false", "no", "off"
    }:
        return

    started = time.monotonic()
    queue_alerted = False
    dead_alerted: int | None = None
    while not stop_event.is_set():
        if time.monotonic() - started >= 20.0:
            for worker_name, worker_future in (
                ("priority buyer worker", priority_future),
                ("FunPay poller", poller_future),
            ):
                if not worker_future.done():
                    continue
                if stop_event.is_set():
                    break
                try:
                    error = worker_future.exception(timeout=0)
                except Exception as exc:
                    error = exc
                logger.critical(
                    "[%s] %s stopped unexpectedly: %s; restarting process",
                    account_id,
                    worker_name,
                    error,
                )
                os._exit(76)

        try:
            metrics = await runtime.run_in_lane("background", queue_metrics, account_id)
            age = float(metrics.get("oldest_age") or 0.0)
            depth = int(metrics.get("depth") or 0)
            dead = int(metrics.get("dead") or 0)
            if age >= 30.0 and not queue_alerted:
                queue_alerted = True
                await runtime.run_in_lane(
                    "background",
                    manager.bot.send_message,
                    user_id,
                    (
                        "⚠️ Очередь действий покупателей задерживается. "
                        f"Аккаунт: {account_id}; задач: {depth}; "
                        f"старейшая ждёт {int(age)} сек."
                    ),
                )
            elif age < 10.0:
                queue_alerted = False

            if dead_alerted is None:
                dead_alerted = dead
            elif dead > dead_alerted:
                dead_alerted = dead
                await runtime.run_in_lane(
                    "background",
                    manager.bot.send_message,
                    user_id,
                    (
                        "🚨 Не удалось автоматически завершить часть действий покупателей. "
                        f"Аккаунт: {account_id}; задач в ручной проверке: {dead}."
                    ),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[%s] Reliability watchdog check failed", account_id)

        if await sleep_or_stop(stop_event, 5.0):
            break
