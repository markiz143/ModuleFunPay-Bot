import gc

import pytest

from services import memory_hygiene


class _Cycle:
    def __init__(self):
        self.payload = bytearray(64 * 1024)
        self.self_ref = self


def test_collect_once_frees_cycle_garbage_and_trims_heap():
    gc.disable()
    try:
        for _ in range(50):
            _Cycle()
        trims = []
        freed, seconds = memory_hygiene.collect_once(lambda pad: trims.append(pad))
    finally:
        gc.enable()

    assert freed >= 50
    assert seconds >= 0
    assert trims == [0]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", 300.0), ("0", 0.0), ("5", 30.0), ("99999", 3600.0), ("oops", 300.0), ("120", 120.0)],
)
def test_interval_is_clamped(monkeypatch, raw, expected):
    monkeypatch.setenv("MEMORY_GC_INTERVAL_SEC", raw)
    assert memory_hygiene._interval_seconds() == expected


def test_start_can_be_disabled(monkeypatch):
    monkeypatch.setenv("MEMORY_GC_INTERVAL_SEC", "0")
    assert memory_hygiene.start_memory_hygiene() is False


def test_start_freezes_startup_objects_and_is_idempotent(monkeypatch):
    monkeypatch.setenv("MEMORY_GC_INTERVAL_SEC", "3600")
    try:
        assert memory_hygiene.start_memory_hygiene() is True
        assert gc.get_freeze_count() > 0
        assert memory_hygiene.start_memory_hygiene() is True
    finally:
        memory_hygiene.stop_memory_hygiene()
        if memory_hygiene._thread is not None:
            memory_hygiene._thread.join(timeout=5)
        memory_hygiene._thread = None
        gc.unfreeze()
