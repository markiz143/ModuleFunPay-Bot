from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager


logger = logging.getLogger("services.work_priority")

_condition = threading.Condition(threading.RLock())
_foreground_counts: dict[int, int] = {}
_foreground_since: dict[int, float] = {}


@contextmanager
def foreground_work(account_id: int, operation: str = "buyer"):
    key = int(account_id)
    with _condition:
        _foreground_counts[key] = _foreground_counts.get(key, 0) + 1
        _foreground_since.setdefault(key, time.monotonic())
        _condition.notify_all()
    logger.debug("[%s] foreground entered: %s", key, operation)
    try:
        yield
    finally:
        with _condition:
            remaining = max(0, _foreground_counts.get(key, 1) - 1)
            if remaining:
                _foreground_counts[key] = remaining
            else:
                _foreground_counts.pop(key, None)
                _foreground_since.pop(key, None)
            _condition.notify_all()
        logger.debug("[%s] foreground left: %s", key, operation)


def foreground_active(account_id: int) -> bool:
    with _condition:
        return _foreground_counts.get(int(account_id), 0) > 0


def wait_for_foreground_clear(
    account_id: int,
    *,
    stop_event=None,
    max_wait: float | None = None,
) -> bool:
    key = int(account_id)
    started = time.monotonic()
    with _condition:
        while _foreground_counts.get(key, 0) > 0:
            if stop_event is not None and stop_event.is_set():
                return False
            if max_wait is not None and time.monotonic() - started >= max_wait:
                return True
            _condition.wait(timeout=0.2)
    return True


def background_should_yield(account_id: int, task: str = "background") -> bool:
    active = foreground_active(account_id)
    if active:
        logger.info("[%s] %s yielded to buyer work", account_id, task)
    return active


def priority_snapshot(account_id: int) -> dict[str, float | int]:
    key = int(account_id)
    with _condition:
        count = _foreground_counts.get(key, 0)
        since = _foreground_since.get(key)
    return {
        "foreground_active": count,
        "foreground_age_seconds": max(0.0, time.monotonic() - since) if since else 0.0,
    }
