import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from funpay_api.runner import NewOrderEvent, OrderStatusChangedEvent
from services.reliability_queue import (
    _skip_auto_responses_for_event,
    event_stream_key,
)
from workers.account_poller import _has_durable_order_checkpoint


class _FakeRunner:
    def __init__(self, _account, poll_delay=0):
        self.poll_delay = poll_delay
        self._chat_last_msg = {}
        self.answered_messages = set()
        self._polls = 0
        self._manual_callback = None
        self._stop_event = None

    def set_manual_action_callback(self, callback):
        self._manual_callback = callback

    def restore_state(self, **_state):
        return None

    def get_state(self):
        return {}

    def poll(self):
        self._polls += 1
        if self._polls == 1:
            return [
                NewOrderEvent(
                    order_id=f"ORDER{i}",
                    buyer=f"buyer{i}",
                    lot_name="Lot",
                    price=1.0,
                    status="paid",
                )
                for i in range(6)
            ]
        self._stop_event.set()
        return []


@pytest.mark.asyncio
async def test_new_orders_are_persisted_before_the_next_poll(monkeypatch):
    from workers import account_poller
    from workers import event_handlers

    stop_event = threading.Event()
    runner_holder = {}

    def runner_factory(account, poll_delay=0):
        runner = _FakeRunner(account, poll_delay)
        runner._stop_event = stop_event
        runner_holder["runner"] = runner
        return runner

    persisted = []
    persist_kwargs = []

    def persist(_account_id, _state, events, **kwargs):
        persisted.extend(events)
        persist_kwargs.append(kwargs)
        return len(events)

    async def direct_lane(_account_id, func, *args, **kwargs):
        kwargs.pop("operation", None)
        return func(*args, **kwargs)

    async def no_background(*_args, **_kwargs):
        return None

    async def no_wait(_stop_event, _timeout):
        await asyncio.sleep(0)
        return _stop_event.is_set()

    monkeypatch.setattr(account_poller, "Runner", runner_factory)
    monkeypatch.setattr(account_poller, "persist_polled_events", persist)
    monkeypatch.setattr(account_poller, "run_foreground", direct_lane)
    monkeypatch.setattr(account_poller, "run_background", no_background)
    monkeypatch.setattr(account_poller, "sleep_or_stop", no_wait)
    monkeypatch.setattr(event_handlers, "_mark_chat_greeted", lambda *_: None)
    monkeypatch.setattr(event_handlers, "init_greeted_chats", lambda *_: None)
    monkeypatch.setattr(event_handlers, "get_greeted_chats", lambda *_: [])

    manager = SimpleNamespace(
        bot=object(),
    )
    fp_account = SimpleNamespace(username="seller")

    await account_poller.account_poller_loop(
        manager,
        1,
        fp_account,
        100,
        {},
        stop_event,
    )

    assert runner_holder["runner"]._polls >= 2
    assert [event.order_id for event in persisted] == [f"ORDER{i}" for i in range(6)]
    assert persist_kwargs[0]["resume_paid_orders_from_checkpoint"] is False


async def test_transient_funpay_outage_keeps_poller_alive_and_recovers(monkeypatch):
    from services import vacation_control
    from workers import account_poller, event_handlers

    stop_event = threading.Event()
    runner_holder = {}

    class RecoveringRunner:
        def __init__(self, _account, poll_delay=0):
            self.poll_delay = poll_delay
            self._chat_last_msg = {}
            self.polls = 0

        def set_manual_action_callback(self, _callback):
            return None

        def restore_state(self, **_state):
            return None

        def get_state(self):
            return {}

        def poll(self):
            self.polls += 1
            if self.polls <= 10:
                raise RuntimeError("502 Bad Gateway")
            stop_event.set()
            return []

    def runner_factory(account, poll_delay=0):
        runner = RecoveringRunner(account, poll_delay)
        runner_holder["runner"] = runner
        return runner

    async def direct_lane(_account_id, func, *args, **kwargs):
        kwargs.pop("operation", None)
        return func(*args, **kwargs)

    async def no_background(*_args, **_kwargs):
        return None

    async def no_wait(_stop_event, _timeout):
        await asyncio.sleep(0)
        return _stop_event.is_set()

    outage_marks = []
    recoveries = []

    def mark_down(*_args, **kwargs):
        outage_marks.append(kwargs["workers_stopped"])

    monkeypatch.setattr(account_poller, "Runner", runner_factory)
    monkeypatch.setattr(account_poller, "persist_polled_events", lambda *_a, **_k: 0)
    monkeypatch.setattr(account_poller, "run_foreground", direct_lane)
    monkeypatch.setattr(account_poller, "run_background", no_background)
    monkeypatch.setattr(account_poller, "sleep_or_stop", no_wait)
    monkeypatch.setattr(account_poller, "_mark_account_down", mark_down)
    monkeypatch.setattr(
        account_poller,
        "mark_account_available",
        lambda account_id: recoveries.append(account_id),
    )
    monkeypatch.setattr(vacation_control, "enforce_vacation_lot_state", lambda *_: None)
    monkeypatch.setattr(event_handlers, "_mark_chat_greeted", lambda *_: None)
    monkeypatch.setattr(event_handlers, "init_greeted_chats", lambda *_: None)
    monkeypatch.setattr(event_handlers, "get_greeted_chats", lambda *_: [])

    await account_poller.account_poller_loop(
        SimpleNamespace(bot=object()),
        1,
        SimpleNamespace(username="seller"),
        100,
        {},
        stop_event,
    )

    assert runner_holder["runner"].polls == 11
    assert outage_marks == [False]
    assert recoveries == [1]


def test_checkpoint_resume_enables_only_paid_order_events():
    paid_order = NewOrderEvent("PAID-1", "buyer", "Lot", 1.0, "paid")
    pending_order = NewOrderEvent("PENDING-1", "buyer", "Lot", 1.0, "pending")
    message = SimpleNamespace(username="buyer", chat_id=123)

    assert _has_durable_order_checkpoint({}) is False
    assert _has_durable_order_checkpoint({"known_order_ids": {}}) is False
    assert _has_durable_order_checkpoint({"last_order_tag": "checkpoint"}) is True
    assert _has_durable_order_checkpoint({"known_order_ids": {"OLD": "paid"}}) is True

    assert _skip_auto_responses_for_event(
        paid_order,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=True,
    ) is False
    assert _skip_auto_responses_for_event(
        pending_order,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=True,
    ) is True
    closed_order = NewOrderEvent("CLOSED-1", "buyer", "Lot", 1.0, "closed")
    refunded_order = NewOrderEvent("REFUND-1", "buyer", "Lot", 1.0, "refunded")
    assert _skip_auto_responses_for_event(
        closed_order,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=True,
    ) is False
    assert _skip_auto_responses_for_event(
        refunded_order,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=True,
    ) is True
    assert _skip_auto_responses_for_event(
        closed_order,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=False,
    ) is True
    assert _skip_auto_responses_for_event(
        message,
        skip_auto_responses=True,
        resume_paid_orders_from_checkpoint=True,
    ) is True


def test_events_of_same_buyer_share_one_durable_ordering_key():
    first = NewOrderEvent("A", "same_buyer", "Lot", 1.0, "paid")
    second = NewOrderEvent("B", "same_buyer", "Other", 2.0, "paid")

    assert event_stream_key(first) == event_stream_key(second)

    chat_event = SimpleNamespace(username="SAME_BUYER", chat_id=123)
    assert event_stream_key(first) == event_stream_key(chat_event)


@pytest.mark.asyncio
async def _legacy_same_buyer_direct_dispatch_test(monkeypatch):
    from workers import account_poller
    from workers import event_handlers

    class MixedBuyerRunner(_FakeRunner):
        def poll(self):
            self._polls += 1
            if self._polls == 1:
                return [
                    NewOrderEvent("SAME-1", "same", "Lot", 1.0, "paid"),
                    NewOrderEvent("SAME-2", "same", "Lot", 1.0, "paid"),
                    NewOrderEvent("OTHER-1", "other1", "Lot", 1.0, "paid"),
                    NewOrderEvent("OTHER-2", "other2", "Lot", 1.0, "paid"),
                ]
            self._stop_event.set()
            return []

    stop_event = threading.Event()

    def runner_factory(account, poll_delay=0):
        runner = MixedBuyerRunner(account, poll_delay)
        runner._stop_event = stop_event
        return runner

    active_total = 0
    peak_total = 0
    active_by_buyer = {}
    peak_same = 0
    same_order = []
    guard = threading.Lock()

    def handle_event(_bot, _account_id, _user_id, _fp, event, _initial_sync):
        nonlocal active_total, peak_total, peak_same
        with guard:
            active_total += 1
            peak_total = max(peak_total, active_total)
            active_by_buyer[event.buyer] = active_by_buyer.get(event.buyer, 0) + 1
            if event.buyer == "same":
                peak_same = max(peak_same, active_by_buyer[event.buyer])
        time.sleep(0.05)
        with guard:
            if event.buyer == "same":
                same_order.append(event.order_id)
            active_by_buyer[event.buyer] -= 1
            active_total -= 1

    async def no_wait(_stop_event, _timeout):
        await asyncio.sleep(0)
        return _stop_event.is_set()

    monkeypatch.setattr(account_poller, "Runner", runner_factory)
    monkeypatch.setattr(account_poller, "sleep_or_stop", no_wait)
    monkeypatch.setattr(account_poller, "ORDER_EVENT_MAX_CONCURRENCY", 3)
    monkeypatch.setattr(event_handlers, "handle_event", handle_event)
    monkeypatch.setattr(event_handlers, "_mark_chat_greeted", lambda *_: None)
    monkeypatch.setattr(event_handlers, "init_greeted_chats", lambda *_: None)
    monkeypatch.setattr(event_handlers, "get_greeted_chats", lambda *_: [])

    await account_poller.account_poller_loop(
        SimpleNamespace(bot=object(), save_runner_state=lambda *_: None),
        1,
        SimpleNamespace(username="seller"),
        100,
        {},
        stop_event,
    )

    assert peak_total >= 2
    assert peak_same == 1
    assert same_order == ["SAME-1", "SAME-2"]


def _chat(chat_id, *messages):
    return {"type": "chat_node", "data": {"node": {"id": chat_id}, "messages": [
        {"id": number, "author": author, "html": f'<div class="chat-msg-text">{text}</div>'}
        for number, author, text in messages]}}


@pytest.mark.parametrize("minutes, answers", [
    (1, {"!код": True, "а скидка?": False, "спасибо": True}),
    (600, {"!код": False, "а скидка?": False, "спасибо": False}),
])
@pytest.mark.asyncio
async def test_messages_written_during_a_restart(patch_sync_session, monkeypatch, minutes, answers):
    from datetime import datetime, timedelta

    from database.models import CoreEventTask, WorkerState
    from services import reliability_queue
    from workers import account_poller, event_handlers
    from workers.manager import WorkerManager

    database = patch_sync_session.new
    monkeypatch.setattr("workers.manager.get_session_sync", database)
    monkeypatch.setattr(reliability_queue, "get_session_sync", database)
    monkeypatch.setattr("database.session.get_session_sync", database)
    by_hand = []
    monkeypatch.setattr(account_poller.registry, "seller_wrote", lambda _account, chat, _name: by_hand.append(chat))
    with database() as session:
        session.add(WorkerState(account_id=1, chat_last_msg='{"5": 100, "6": 200}', last_chat_tag="t",
                                polled_at=datetime.utcnow() - timedelta(minutes=minutes)))
    marker, stop_event = "\u2061", threading.Event()
    nodes = [_chat(5, (100, 42, "старое"), (101, 42, "!код")),
             _chat(6, (201, 43, "а скидка?"), (202, 7, "нет"), (203, 43, "спасибо"), (204, 7, marker + "приветствие"))]

    def updates(chat_ids=(), **_tags):
        if chat_ids:
            return {"objects": nodes}
        return {"objects": [{"type": "chat_bookmarks", "tag": "n", "data": {"html": "".join(
            f'<a class="contact-item" data-id="{chat}" data-node-msg="{last}"><div class="media-user-name">b{chat}</div></a>'
            for chat, last in ((5, 101), (6, 204)))}}]}

    async def direct(_account_id, func, *args, operation="", **kwargs):
        if operation not in ("funpay-poll", "persist-runner-events"):
            stop_event.set()
            return None
        return func(*args, **kwargs)

    async def no_background(*_args, **_kwargs):
        return None

    monkeypatch.setattr(account_poller, "run_foreground", direct)
    monkeypatch.setattr(account_poller, "run_background", no_background)
    monkeypatch.setattr(event_handlers, "init_greeted_chats", lambda *_: None)
    monkeypatch.setattr(event_handlers, "get_greeted_chats", lambda *_: [])
    account = SimpleNamespace(username="seller", id=7, get_runner_updates=updates, _bot_character=marker)
    state = WorkerManager._load_worker_state(SimpleNamespace(), 1)
    await account_poller.account_poller_loop(SimpleNamespace(bot=None), 1, account, 100, state, stop_event)

    with database() as session:
        queued = [reliability_queue.deserialize_event(task.payload_json) for task in session.query(CoreEventTask)]
        assert {event.text: not skipped for event, skipped in queued} == answers
        assert by_hand == [6]
        saved = session.query(WorkerState).one()
        assert account_poller._after_short_break({"polled_at": saved.polled_at, "chat_last_msg": {5: 101}})


def test_confirmation_during_a_restart_is_handled_but_a_refund_is_not_delivered():
    def skipped(event):
        return _skip_auto_responses_for_event(event, skip_auto_responses=True, resume_paid_orders_from_checkpoint=True,
                                              after_short_break=True)

    assert not skipped(OrderStatusChangedEvent("A", "buyer", "Lot", 1.0, "paid", "closed"))
    assert not skipped(NewOrderEvent("B", "buyer", "Lot", 1.0, "paid"))
    assert skipped(NewOrderEvent("C", "buyer", "Lot", 1.0, "refunded"))


def test_a_database_without_the_time_of_the_last_poll_gets_it():
    from sqlalchemy import create_engine, inspect, text

    from database.migrations import _worker_polled_at

    with create_engine("sqlite://").begin() as connection:
        connection.execute(text("CREATE TABLE worker_states (id INTEGER)"))
        _worker_polled_at(connection)
        _worker_polled_at(connection)
        assert "polled_at" in {column["name"] for column in inspect(connection).get_columns("worker_states")}
