from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

logger = logging.getLogger("services.loop_lag")

TICK = 0.05
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
_SKIP_PARTS = ("site-packages", "lib\\asyncio", "lib/asyncio", "loop_lag_monitor.py")
_REPORT_INTERVAL = 5.0


def _enabled() -> bool:
    return os.getenv("LOOP_LAG_MONITOR", "true").lower() not in ("0", "false", "no", "off")


def _threshold_s() -> float:
    try:
        ms = float(os.getenv("LOOP_LAG_WARN_MS", "300"))
    except ValueError:
        ms = 300.0
    return max(50.0, ms) / 1000.0


def project_frames(frame, limit: int = 4) -> list[str]:
    out: list[str] = []
    for fs in traceback.extract_stack(frame):
        name = fs.filename
        if not name.startswith(_PROJECT_ROOT) or any(part in name for part in _SKIP_PARTS):
            continue
        rel = os.path.relpath(name, _PROJECT_ROOT).replace("\\", "/")
        out.append(f"{rel}:{fs.lineno} {fs.name}")
    return out[-limit:]


class LoopLagMonitor:
    def __init__(self, loop: asyncio.AbstractEventLoop, loop_thread_id: int, threshold_s: float) -> None:
        self._loop = loop
        self._loop_thread_id = loop_thread_id
        self._threshold = threshold_s
        self._last_tick = time.monotonic()
        self._stop = threading.Event()
        self._last_report: dict[str, float] = {}
        self.stalls = 0

    async def _ticker(self) -> None:
        while not self._stop.is_set():
            self._last_tick = time.monotonic()
            await asyncio.sleep(TICK)

    def _watch(self) -> None:
        stall_started: float | None = None
        samples: Counter[tuple[str, ...]] = Counter()
        while not self._stop.wait(TICK):
            lag = time.monotonic() - self._last_tick
            if lag >= self._threshold:
                if stall_started is None:
                    stall_started = self._last_tick
                frame = sys._current_frames().get(self._loop_thread_id)
                samples[tuple(project_frames(frame)) if frame is not None else ()] += 1
                continue
            if stall_started is not None:
                duration_ms = (time.monotonic() - stall_started) * 1000
                sample = list(samples.most_common(1)[0][0]) if samples else []
                self._report(duration_ms, sample)
                stall_started = None
                samples.clear()

    def _report(self, duration_ms: float, sample: list[str]) -> None:
        self.stalls += 1
        where = " <- ".join(reversed(sample)) or "outside project code (library/IO)"
        key = sample[-1] if sample else "?"
        now = time.monotonic()
        if now - self._last_report.get(key, 0.0) < _REPORT_INTERVAL:
            return
        self._last_report[key] = now
        logger.warning("Event loop blocked %.0f ms at %s", duration_ms, where)

    def start(self) -> None:
        self._loop.call_soon_threadsafe(lambda: self._loop.create_task(self._ticker()))
        threading.Thread(target=self._watch, name="loop-lag-monitor", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


def start_loop_lag_monitor(loop: asyncio.AbstractEventLoop, loop_thread_id: int | None) -> LoopLagMonitor | None:
    if not _enabled() or loop_thread_id is None:
        return None
    try:
        monitor = LoopLagMonitor(loop, loop_thread_id, _threshold_s())
        monitor.start()
        logger.info("Loop lag monitor started (warn > %.0f ms)", monitor._threshold * 1000)
        return monitor
    except Exception as error:
        logger.warning("Loop lag monitor not started: %s", type(error).__name__)
        return None
