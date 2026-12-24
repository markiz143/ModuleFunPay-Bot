from __future__ import annotations

import concurrent.futures
import os
import sys
import threading
import time
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SALUT_TEST_MODE", "1")
os.environ.setdefault(
    "DATABASE_URL", f"sqlite:///{Path(__file__).with_name('shutdown_smoke.db').as_posix()}"
)

from workers.manager import WorkerManager


def main() -> None:
    manager = WorkerManager.__new__(WorkerManager)
    manager._stop_event = threading.Event()
    manager._workers_lock = threading.RLock()
    stop_event = threading.Event()
    pending = [concurrent.futures.Future() for _ in range(12)]
    names = (
        "priority_events", "reliability_watchdog", "poller",
        "ark_monitor", "ark_avail", "ark_price",
    )
    worker = {"stop": stop_event}
    worker.update(dict(zip(names, pending[:6])))
    for index, future in enumerate(pending[6:]):
        worker[f"background_{index}"] = future
    manager._account_workers = {1: worker}
    manager._async_futures = list(pending)

    started = time.monotonic()
    manager.stop_all(timeout=0.05)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, elapsed
    assert stop_event.is_set()
    print("SHUTDOWN_BUDGET_SMOKE_OK", round(elapsed, 3))


if __name__ == "__main__":
    main()
