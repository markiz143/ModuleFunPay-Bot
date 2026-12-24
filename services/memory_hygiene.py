from __future__ import annotations

import ctypes
import ctypes.util
import gc
import logging
import os
import sys
import threading
import time

logger = logging.getLogger(__name__)

_thread: threading.Thread | None = None
_stop = threading.Event()


def _interval_seconds() -> float:
    try:
        value = float(os.getenv("MEMORY_GC_INTERVAL_SEC", "300") or 300)
    except ValueError:
        value = 300.0
    return 0.0 if value <= 0 else max(30.0, min(value, 3600.0))


def _load_malloc_trim():
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        return trim
    except (OSError, AttributeError):
        return None


def collect_once(malloc_trim=None) -> tuple[int, float]:
    started = time.perf_counter()
    freed = gc.collect()
    if malloc_trim is not None:
        try:
            malloc_trim(0)
        except Exception:  # pragma: no cover - trim is best effort
            pass
    return freed, time.perf_counter() - started


def _run(interval: float) -> None:
    malloc_trim = _load_malloc_trim()
    while not _stop.wait(interval):
        try:
            freed, seconds = collect_once(malloc_trim)
            level = logging.WARNING if seconds >= 0.5 else logging.INFO
            logger.log(level, "Memory GC: freed %d objects in %.0f ms", freed, seconds * 1000)
        except Exception:
            logger.exception("Memory GC failed")


def start_memory_hygiene() -> bool:
    global _thread
    interval = _interval_seconds()
    if interval <= 0:
        logger.info("Memory GC: disabled")
        return False
    if _thread is not None and _thread.is_alive():
        return True
    gc.collect()
    gc.freeze()
    _stop.clear()
    _thread = threading.Thread(target=_run, args=(interval,), name="memory-gc", daemon=True)
    _thread.start()
    logger.info("Memory GC: every %.0f s, %d startup objects frozen", interval, gc.get_freeze_count())
    return True


def stop_memory_hygiene() -> None:
    _stop.set()
