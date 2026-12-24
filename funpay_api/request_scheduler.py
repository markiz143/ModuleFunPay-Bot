from __future__ import annotations

import hashlib
import math
import threading
import time
from concurrent.futures import Future
from functools import wraps
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from funpay_api.exceptions import RequestCancelled, RequestError

_local = threading.local()
_price_lock = threading.Lock()
_price_flights = {}


def coalesce_price_updates(func):
    @wraps(func)
    def invoke(account, lot_id, price, node_id=None, *, active=None, amount=None, image_ids=None,
               text_fields=None, field_overrides=None):
        key = (hashlib.sha256(str(account.golden_key).encode()).digest(),
               lot_id, price, node_id, active, amount,
               tuple(image_ids) if image_ids is not None else None,
               tuple(sorted(text_fields.items())) if text_fields else None,
               tuple(sorted(field_overrides.items())) if field_overrides else None)
        with _price_lock:
            future = _price_flights.get(key)
            owner = future is None
            if owner:
                future = _price_flights[key] = Future()
        if not owner:
            return future.result()
        try:
            result = func(account, lot_id, price, node_id, active=active,
                          amount=amount, image_ids=image_ids, text_fields=text_fields,
                          field_overrides=field_overrides)
            future.set_result(result)
            return result
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with _price_lock:
                _price_flights.pop(key, None)
    return invoke


@contextmanager
def request_priority(background=False, stop_event=None):
    previous = getattr(_local, "scope", (False, None))
    _local.scope = (background, stop_event)
    try:
        yield
    finally:
        _local.scope = previous


def request_keys(golden_key, proxy):
    keys = ["account:" + hashlib.sha256(str(golden_key).encode()).hexdigest()]
    for value in (proxy or {}).values():
        parsed = urlsplit(value if "://" in value else "http://" + value)
        default_port = {"http": 80, "https": 443, "socks5": 1080, "socks5h": 1080}.get(parsed.scheme)
        endpoint = f"{parsed.hostname}:{parsed.port or default_port}"
        keys.append("proxy:" + hashlib.sha256(endpoint.encode()).hexdigest())
    return tuple(sorted(set(keys)))


def retry_after_seconds(value, wall_time=None):
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(str(value)).timestamp() - (
                time.time() if wall_time is None else wall_time
            )
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


@dataclass
class _Budget:
    active: int = 0
    background_active: int = 0
    foreground_waiting: int = 0
    next_start: float = 0
    next_background: float = 0
    cooldown: float = 0
    strikes: int = 0
    failures: int = 0
    successes: int = 0


class RequestScheduler:
    def __init__(self, interval=0.25, background_interval=1.5, concurrency=2):
        self.interval = interval
        self.background_interval = background_interval
        self.concurrency = concurrency
        self._condition = threading.Condition()
        self._budgets = {}

    @contextmanager
    def slot(self, keys, *, background=False, stop_event=None):
        queued = time.monotonic()
        with self._condition:
            budgets = [self._budgets.setdefault(key, _Budget()) for key in set(keys)]
            if not background:
                for budget in budgets:
                    budget.foreground_waiting += 1
            try:
                while True:
                    if stop_event is not None and stop_event.is_set():
                        raise RequestCancelled("FunPay request cancelled before sending")
                    now = time.monotonic()
                    ready = all(
                        now >= max(b.cooldown, b.next_start,
                                   b.next_background if background else 0)
                        and b.active < self.concurrency
                        and (not background or (
                            not b.background_active and not b.foreground_waiting
                        )) for b in budgets
                    )
                    if ready:
                        for b in budgets:
                            b.active += 1
                            b.background_active += int(background)
                            b.next_start = now + self.interval
                            if background:
                                b.next_background = now + self.background_interval
                        break
                    self._condition.wait(timeout=0.1)
            finally:
                if not background:
                    for b in budgets:
                        b.foreground_waiting -= 1
                    self._condition.notify_all()
        try:
            yield time.monotonic() - queued
        finally:
            with self._condition:
                for b in budgets:
                    b.active -= 1
                    b.background_active -= int(background)
                self._condition.notify_all()

    def observe(self, keys, status, retry_after=None):
        with self._condition:
            now = time.monotonic()
            for key in set(keys):
                b = self._budgets.setdefault(key, _Budget())
                if status == 429:
                    b.strikes = min(b.strikes + 1, 6)
                    delay = retry_after_seconds(retry_after)
                    if delay is None:
                        delay = min(300, 15 * 2 ** (b.strikes - 1))
                    b.cooldown = max(b.cooldown, now + delay)
                    b.successes = 0
                elif status in (500, 502, 503, 504):
                    b.failures = min(b.failures + 1, 4)
                    delay = max(min(15, 2 ** b.failures), retry_after_seconds(retry_after) or 0)
                    b.cooldown = max(b.cooldown, now + delay)
                    b.successes = 0
                elif 200 <= status < 400 and now >= b.cooldown:
                    b.successes += 1
                    if b.successes >= 5:
                        b.strikes = max(0, b.strikes - 1)
                        b.failures = max(0, b.failures - 1)
                        b.successes = 0
            self._condition.notify_all()

    def snapshot(self, keys):
        with self._condition:
            budgets = [self._budgets[k] for k in set(keys) if k in self._budgets]
            return {
                "cooldown_seconds": max([0.0] + [b.cooldown - time.monotonic() for b in budgets]),
                "active": max([0] + [b.active for b in budgets]),
                "foreground_waiting": max([0] + [b.foreground_waiting for b in budgets]),
            }


scheduler = RequestScheduler()


@contextmanager
def scheduled_request(golden_key, proxy):
    background, stop_event = getattr(_local, "scope", (False, None))
    keys = request_keys(golden_key, proxy)
    with scheduler.slot(keys, background=background, stop_event=stop_event) as waited:
        yield keys, waited
