import asyncio
import threading
from contextlib import asynccontextmanager
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from funpay_api.runner import NewMessageEvent, Runner
from workers import order_reminder, priority_event_worker
from database.models import CoreEventTask
from services import reliability_queue


@pytest.mark.parametrize('settings', [None, SimpleNamespace(reminder_enabled=False)])
def test_disabled_reminder_releases_database_before_sleep(monkeypatch, settings):
    connection_held = False
    waited = []
    held_at_sleep = []

    @asynccontextmanager
    async def session():
        nonlocal connection_held
        connection_held = True

        async def execute(statement):
            return SimpleNamespace(scalar_one_or_none=lambda: settings)

        try:
            yield SimpleNamespace(execute=execute)
        finally:
            connection_held = False

    async def sleep(stop, duration):
        held_at_sleep.append(connection_held)
        waited.append(duration)
        return True

    monkeypatch.setattr(order_reminder, 'get_session', session)
    monkeypatch.setattr(order_reminder, 'sleep_or_stop', sleep)
    monkeypatch.setattr(order_reminder, 'AsyncAccount', lambda account: account)
    asyncio.run(order_reminder.order_reminder_loop(
        None, 1, SimpleNamespace(username='test'), 2, threading.Event(),
    ))
    assert waited == [order_reminder.POLL_INTERVAL_SECONDS]
    assert held_at_sleep == [False], 'A sleeping account must not reserve a DB connection'


def test_idle_queue_backs_off_but_still_processes_new_durable_work(monkeypatch):
    stop = threading.Event()
    sleeps = []
    handled = []
    claims = 0
    task = SimpleNamespace(id=42, stream_key='buyer:1', payload_json='{}', event_type='NewMessageEvent')

    async def lane(lane_name, function, *args, **kwargs):
        return function(*args, **kwargs)

    def claim(*args, **kwargs):
        nonlocal claims
        claims += 1
        return [task] if claims == 5 else []

    async def sleep(stop_event, wakeup, duration):
        sleeps.append(duration)
        await asyncio.sleep(0)
        return False

    async def handle(*args, **kwargs):
        handled.append(42)

    def done(*args):
        stop.set()
        return True

    monkeypatch.setattr(priority_event_worker.runtime, 'run_in_lane', lane)
    monkeypatch.setattr(priority_event_worker, 'claim_event_tasks', claim)
    monkeypatch.setattr(priority_event_worker, '_wait_for_event_work', sleep)
    monkeypatch.setattr(priority_event_worker, 'recover_running_tasks', lambda *a: 0)
    monkeypatch.setattr(priority_event_worker, 'prune_completed_tasks', lambda *a: 0)
    monkeypatch.setattr(priority_event_worker, 'update_worker_heartbeat', lambda *a, **k: None)
    monkeypatch.setattr(priority_event_worker, 'vacation_automations_paused', lambda *a: False)
    monkeypatch.setattr(priority_event_worker, 'deserialize_event', lambda payload: (object.__new__(NewMessageEvent), False))
    monkeypatch.setattr(priority_event_worker, 'run_foreground', handle)
    monkeypatch.setattr(priority_event_worker, 'mark_event_done', done)
    asyncio.run(asyncio.wait_for(priority_event_worker.priority_event_worker_loop(
        SimpleNamespace(bot=None), 1, None, 2, stop,
    ), timeout=2))
    assert handled == [42]
    assert sleeps[:4] == [0.3, 0.6, 1.2, 2.4]
    assert max(sleeps) <= 5.0


def test_queue_metrics_and_deferred_expired_lease_recovery(sync_session, monkeypatch):
    @contextmanager
    def session_scope():
        with sync_session() as session:
            yield session
            session.commit()

    monkeypatch.setattr(reliability_queue, 'get_session_sync', session_scope)
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(reliability_queue, 'utcnow', lambda: now)
    with session_scope() as session:
        for index, status in enumerate(('queued', 'retry', 'running', 'dead', 'done')):
            session.add(CoreEventTask(
                account_id=1, event_key=str(index), event_type='NewMessageEvent',
                stream_key='buyer:'+str(index), payload_json='{}', status=status,
                created_at=now-timedelta(seconds=10+index),
                lease_until=now-timedelta(seconds=1) if status == 'running' else None,
            ))
    metrics = reliability_queue.queue_metrics(1)
    assert metrics['depth'] == 3
    assert metrics['dead'] == 1
    assert metrics['oldest_age'] == 11
    assert reliability_queue.queue_metrics(999) == {'depth': 0, 'oldest_age': 0.0, 'dead': 0}
    ready = reliability_queue.claim_event_tasks(1, 'worker', recover_expired=False)
    assert len(ready) == 2
    recovered = reliability_queue.claim_event_tasks(1, 'worker', recover_expired=True)
    assert len(recovered) == 1
    assert recovered[0].stream_key == 'buyer:2'


@pytest.mark.parametrize('wrapper', ['{}', '<section>{}</section>', '<html><body>{}</body></html>'])
def test_bookmark_parser_preserves_entities_names_and_duplicate_filtering(wrapper):
    account = SimpleNamespace(id=999, get_runner_updates=Mock(return_value={
        'objects': [{'type': 'chat_node', 'data': {'node': {'id': 11}, 'messages': [
            {'id': 6, 'author': 123, 'html': '<div class="chat-msg-text">Привет &amp; пока</div>'},
        ]}}],
    }))
    runner = Runner(account)
    runner._first_request = False
    runner._chat_last_msg[11] = 5
    fragment = '<a class="selected contact-item other" data-id="11" data-node-msg="6"><div class="media-user-name extra">Иван <span>&amp; Co</span></div></a>'
    obj = {'tag': 'next', 'data': {'html': wrapper.format(fragment)}}
    events = runner._parse_chat_updates(obj)
    assert [(e.chat_id, e.chat_name, e.message_id, e.text) for e in events] == [(11, 'Иван & Co', 6, 'Привет & пока')]
    assert runner._parse_chat_updates(obj) == []
    account.get_runner_updates.assert_called_once()


def test_bookmark_parser_accepts_empty_and_skips_invalid_chat_ids():
    account = SimpleNamespace(id=999, get_runner_updates=Mock())
    runner = Runner(account)
    assert runner._parse_chat_updates({'data': {'html': '  \n'}}) == []
    assert runner._parse_chat_updates({'data': {'html': '<a class="contact-item" data-id="bad"></a><a class="contact-item" data-id="8" data-node-msg="3"></a>'}}) == []
    assert runner._chat_last_msg == {8: 3}
    account.get_runner_updates.assert_not_called()


def test_runner_counts_only_unmarked_seller_message_as_manual_action():
    marker = "\u2061"
    account = SimpleNamespace(
        id=999,
        _bot_character=marker,
        get_runner_updates=Mock(return_value={
            "objects": [{
                "type": "chat_node",
                "data": {
                    "node": {"id": 11},
                    "messages": [
                        {
                            "id": 6,
                            "author": 999,
                            "html": f'<div class="chat-msg-text">{marker}Автоответ</div>',
                        },
                        {
                            "id": 7,
                            "author": 999,
                            "html": '<div class="chat-msg-text">Ответ продавца</div>',
                        },
                    ],
                },
            }],
        }),
    )
    callback = Mock()
    runner = Runner(account)
    runner.set_manual_action_callback(callback)
    runner._first_request = False
    runner._chat_last_msg[11] = 5

    events = runner._parse_chat_updates({
        "tag": "next",
        "data": {
            "html": (
                '<a class="contact-item" data-id="11" data-node-msg="7">'
                '<div class="media-user-name">Buyer</div></a>'
            ),
        },
    })

    assert events == []
    callback.assert_called_once_with(chat_id=11, chat_name="Buyer")


def test_queue_wait_is_woken_immediately_and_observes_shutdown():
    async def scenario():
        stop = threading.Event()
        wakeup = asyncio.Event()
        waiter = asyncio.create_task(priority_event_worker._wait_for_event_work(stop, wakeup, 5))
        await asyncio.sleep(0)
        wakeup.set()
        assert await asyncio.wait_for(waiter, .5) is False
        wakeup.clear()
        waiter = asyncio.create_task(priority_event_worker._wait_for_event_work(stop, wakeup, 5))
        await asyncio.sleep(0)
        stop.set()
        assert await asyncio.wait_for(waiter, .5) is True
    asyncio.run(scenario())


def test_event_wakeup_follows_commit_and_does_not_repeat_for_duplicate(sync_session, monkeypatch):
    committed = False
    observed = []

    @contextmanager
    def session_scope():
        nonlocal committed
        committed = False
        with sync_session() as session:
            yield session
            session.commit()
            committed = True

    monkeypatch.setattr(reliability_queue, 'get_session_sync', session_scope)
    event = NewMessageEvent(chat_id=1, chat_name='buyer', message_id=1, author_id=2, text='hello')

    def wake():
        observed.append(committed)

    reliability_queue.register_event_wakeup(1, wake)
    try:
        assert reliability_queue.persist_polled_events(1, {}, [event], skip_auto_responses=False) == 1
        assert reliability_queue.persist_polled_events(1, {}, [event], skip_auto_responses=False) == 0
        assert observed == [True]
        replacement = lambda: observed.append('replacement')
        reliability_queue.register_event_wakeup(1, replacement)
        reliability_queue.unregister_event_wakeup(1, wake)
        reliability_queue._notify_event_wakeup(1)
        assert observed[-1] == 'replacement'
    finally:
        reliability_queue.unregister_event_wakeup(1, wake)
        if 'replacement' in locals():
            reliability_queue.unregister_event_wakeup(1, replacement)


def test_event_wakeup_is_not_sent_when_transaction_rolls_back(sync_session, monkeypatch):
    observed = []

    @contextmanager
    def failing_session():
        with sync_session() as session:
            yield session
            session.rollback()
            raise RuntimeError('commit failed')

    monkeypatch.setattr(reliability_queue, 'get_session_sync', failing_session)
    event = NewMessageEvent(chat_id=1, chat_name='buyer', message_id=1, author_id=2, text='hello')
    callback = lambda: observed.append(True)
    reliability_queue.register_event_wakeup(1, callback)
    try:
        with pytest.raises(RuntimeError, match='commit failed'):
            reliability_queue.persist_polled_events(1, {}, [event], skip_auto_responses=False)
        assert observed == []
    finally:
        reliability_queue.unregister_event_wakeup(1, callback)
