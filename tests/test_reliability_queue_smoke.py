from __future__ import annotations

import os
import sys
from pathlib import Path


DB_PATH = Path(__file__).with_name("reliability_queue_smoke.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["SALUT_TEST_MODE"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"

from database.models import Base
from database.session import _sync_engine
from funpay_api.runner import NewMessageEvent, NewOrderEvent
from services.reliability_queue import (
    claim_event_tasks,
    deserialize_event,
    mark_event_done,
    persist_polled_events,
    queue_metrics,
    recover_running_tasks,
)


def main() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
    Base.metadata.create_all(_sync_engine)

    message = NewMessageEvent(11, "buyer", 101, 7, "привет")
    order = NewOrderEvent("ORDER-1", "buyer", "lot", 100.0, "paid")
    checkpoint = {
        "last_chat_tag": "chat-1",
        "last_order_tag": "order-1",
        "known_order_ids": ["ORDER-1"],
        "chat_last_msg": {"11": 101},
        "greeted_chat_ids": [11],
    }

    assert persist_polled_events(
        1, checkpoint, [message, order], skip_auto_responses=False
    ) == 2
    assert persist_polled_events(
        1, checkpoint, [message, order], skip_auto_responses=False
    ) == 0
    claimed = claim_event_tasks(1, "smoke-worker", limit=2)
    assert len(claimed) == 2
    decoded = [deserialize_event(item.payload_json)[0] for item in claimed]
    assert {type(item).__name__ for item in decoded} == {
        "NewMessageEvent", "NewOrderEvent"
    }
    assert all(mark_event_done(item.id, "smoke-worker") for item in claimed)
    assert queue_metrics(1)["depth"] == 0

    assert persist_polled_events(
        1,
        checkpoint,
        [NewOrderEvent("ORDER-2", "buyer", "lot", 50.0, "paid")],
        skip_auto_responses=False,
    ) == 1
    interrupted = claim_event_tasks(1, "interrupted-worker", limit=1)
    assert len(interrupted) == 1
    assert recover_running_tasks(1, "smoke restart") == 1
    resumed = claim_event_tasks(1, "resumed-worker", limit=1)
    assert len(resumed) == 1
    assert mark_event_done(resumed[0].id, "resumed-worker")
    assert queue_metrics(1)["depth"] == 0
    print("RELIABILITY_QUEUE_SMOKE_OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        _sync_engine.dispose()
        if DB_PATH.exists():
            DB_PATH.unlink()
