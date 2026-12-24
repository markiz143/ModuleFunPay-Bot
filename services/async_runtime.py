from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import logging
import os
import threading
import time
from typing import Any, Coroutine, Optional


async def sleep_or_stop(stop_event: threading.Event, timeout: float) -> bool:
    # Не ждать через to_thread: спящие воркеры займут весь пул потоков.
    import time as _time
    deadline = _time.monotonic() + timeout
    while True:
        if stop_event.is_set():
            return True
        remaining = deadline - _time.monotonic()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(remaining, 0.5))


logger = logging.getLogger("services.async_runtime")


def _executor_size() -> int:
    try:
        configured = int(os.getenv("ASYNC_EXECUTOR_MAX_WORKERS", "64"))
    except ValueError:
        configured = 64
    return max(8, min(configured, 256))


_EXECUTOR_MAX_WORKERS = _executor_size()


def _lane_size(env_name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        configured = int(os.getenv(env_name, str(default)))
    except ValueError:
        configured = default
    return max(minimum, min(configured, maximum))


_FOREGROUND_MAX_WORKERS = _lane_size("FOREGROUND_EXECUTOR_MAX_WORKERS", 24, 4, 128)
_BACKGROUND_MAX_WORKERS = _lane_size("BACKGROUND_EXECUTOR_MAX_WORKERS", 8, 2, 64)


class AsyncRuntime:
    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._foreground_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._background_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._started = threading.Event()
        self._lock = threading.Lock()
        self._heartbeat_lock = threading.Lock()
        self._last_heartbeat = time.monotonic()
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None
        self._lag_monitor = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return

            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_EXECUTOR_MAX_WORKERS,
                thread_name_prefix="async-pool",
            )
            self._foreground_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_FOREGROUND_MAX_WORKERS,
                thread_name_prefix="buyer-pool",
            )
            self._background_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_BACKGROUND_MAX_WORKERS,
                thread_name_prefix="background-pool",
            )
            self._watchdog_stop.clear()

            def _run() -> None:
                loop = asyncio.new_event_loop()
                loop.set_default_executor(self._executor)
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._started.set()
                logger.info(
                    f"AsyncRuntime started: loop={id(loop)}, "
                    f"default={_EXECUTOR_MAX_WORKERS}, "
                    f"foreground={_FOREGROUND_MAX_WORKERS}, "
                    f"background={_BACKGROUND_MAX_WORKERS}"
                )
                loop.create_task(self._heartbeat_loop())
                try:
                    loop.run_forever()
                finally:
                    try:
                        pending = asyncio.all_tasks(loop)
                        for task in pending:
                            task.cancel()
                        if pending:
                            loop.run_until_complete(
                                asyncio.gather(*pending, return_exceptions=True)
                            )
                        loop.run_until_complete(loop.shutdown_asyncgens())
                    except Exception as e:
                        logger.warning(f"AsyncRuntime shutdown error: {e}")
                    finally:
                        loop.close()
                        logger.info("AsyncRuntime loop closed")

            self._thread = threading.Thread(
                target=_run, name="async-runtime", daemon=True
            )
            self._thread.start()
            self._started.wait(timeout=5)
            if self._loop is None:
                raise RuntimeError("AsyncRuntime failed to start within 5s")
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop,
                name="async-runtime-watchdog",
                daemon=True,
            )
            self._watchdog_thread.start()
            from services.loop_lag_monitor import start_loop_lag_monitor
            self._lag_monitor = start_loop_lag_monitor(self._loop, self._thread.ident)
            switch_ms = os.getenv("PY_SWITCH_INTERVAL_MS", "").strip()
            if switch_ms:
                try:
                    import sys as _sys
                    _sys.setswitchinterval(max(0.0005, float(switch_ms) / 1000.0))
                    logger.info("GIL switch interval set to %s ms", switch_ms)
                except ValueError:
                    logger.warning("PY_SWITCH_INTERVAL_MS is not a number: %r", switch_ms)
            try:
                from services.ui_executor import install as install_ui_executor
                install_ui_executor()
            except Exception as error:
                logger.warning("UI executor not installed: %s", type(error).__name__)

    def stop(self, timeout: float = 10.0) -> None:
        with self._lock:
            if self._loop is None:
                return
            monitor = getattr(self, "_lag_monitor", None)
            if monitor is not None:
                monitor.stop()
                self._lag_monitor = None
            self._watchdog_stop.set()
            loop = self._loop
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception as e:
                logger.warning(f"AsyncRuntime stop call failed: {e}")
            if self._thread:
                self._thread.join(timeout=timeout)
            if self._watchdog_thread:
                self._watchdog_thread.join(timeout=min(timeout, 2.0))
            if self._executor:
                self._executor.shutdown(wait=False, cancel_futures=True)
            if self._foreground_executor:
                self._foreground_executor.shutdown(wait=False, cancel_futures=True)
            if self._background_executor:
                self._background_executor.shutdown(wait=False, cancel_futures=True)
            self._loop = None
            self._thread = None
            self._executor = None
            self._foreground_executor = None
            self._background_executor = None
            self._watchdog_thread = None
            self._started.clear()

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("AsyncRuntime not started. Call runtime.start() first.")
        return self._loop

    def submit(self, coro: Coroutine[Any, Any, Any]) -> concurrent.futures.Future:
        if self._loop is None:
            raise RuntimeError("AsyncRuntime not started")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def run_sync(self, coro: Coroutine[Any, Any, Any], timeout: float | None = None) -> Any:
        return self.submit(coro).result(timeout=timeout)

    async def run_in_lane(self, lane: str, func, /, *args, **kwargs):
        if self._loop is None:
            raise RuntimeError("AsyncRuntime not started")
        if lane == "foreground":
            executor = self._foreground_executor
        elif lane == "background":
            executor = self._background_executor
        else:
            executor = self._executor
        if executor is None:
            raise RuntimeError(f"AsyncRuntime {lane} executor is not available")
        call = functools.partial(func, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(executor, call)

    async def _heartbeat_loop(self) -> None:
        while True:
            with self._heartbeat_lock:
                self._last_heartbeat = time.monotonic()
            await asyncio.sleep(1.0)

    def heartbeat_age(self) -> float:
        with self._heartbeat_lock:
            return max(0.0, time.monotonic() - self._last_heartbeat)

    def _watchdog_loop(self) -> None:
        try:
            threshold = float(os.getenv("ASYNC_RUNTIME_WATCHDOG_SEC", "45"))
        except ValueError:
            threshold = 45.0
        threshold = max(15.0, threshold)
        enabled = os.getenv("ASYNC_RUNTIME_WATCHDOG_ENABLED", "1").strip().lower()
        if enabled in {"0", "false", "no", "off"}:
            return
        while not self._watchdog_stop.wait(5.0):
            if not self.is_running():
                continue
            age = self.heartbeat_age()
            if age <= threshold:
                continue
            logger.critical(
                "AsyncRuntime heartbeat stalled for %.1fs; exiting for systemd recovery",
                age,
            )
            os._exit(75)

    def is_running(self) -> bool:
        return self._loop is not None and self._thread is not None and self._thread.is_alive()


runtime = AsyncRuntime()


async def run_foreground(
    account_id: int,
    func,
    /,
    *args,
    operation: str | None = None,
    **kwargs,
):
    from services.work_priority import foreground_work
    from services.vacation_control import wait_for_vacation_resume

    operation_name = operation or getattr(func, "__name__", "buyer")
    vacation_safe_operations = (
        "funpay-poll",
        "persist-runner-events",
        "final-runner-checkpoint",
        "mark-account-down",
        "vacation-lot-enforce",
        "dead-task-alert:",
        "event:",
    )
    if not operation_name.startswith(vacation_safe_operations):
        await wait_for_vacation_resume(account_id)

    def invoke():
        from funpay_api.request_scheduler import request_priority
        with foreground_work(account_id, operation_name), request_priority():
            return func(*args, **kwargs)

    if not runtime.is_running():
        return await asyncio.to_thread(invoke)
    return await runtime.run_in_lane("foreground", invoke)


async def run_background(
    account_id: int,
    func,
    /,
    *args,
    stop_event=None,
    **kwargs,
):
    from services.work_priority import wait_for_foreground_clear
    from services.vacation_control import wait_for_vacation_resume

    if not await wait_for_vacation_resume(account_id, stop_event=stop_event):
        return None

    def invoke():
        if not wait_for_foreground_clear(account_id, stop_event=stop_event):
            return None
        from funpay_api.request_scheduler import request_priority
        with request_priority(background=True, stop_event=stop_event):
            return func(*args, **kwargs)

    if not runtime.is_running():
        return await asyncio.to_thread(invoke)
    return await runtime.run_in_lane("background", invoke)
