from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import func, or_, text

from database.models import CoreEventTask, CoreWorkerHeartbeat, WorkerState
from database.session import get_session_sync
from funpay_api.runner import (
    NewFeedbackEvent,
    NewMessageEvent,
    NewOrderEvent,
    OrderStatusChangedEvent,
)

_event_wakeups: dict[int, Callable[[], None]] = {}
_event_wakeups_lock = threading.Lock()


def register_event_wakeup(account_id: int, callback: Callable[[], None]) -> None:
    with _event_wakeups_lock:
        _event_wakeups[int(account_id)] = callback


def unregister_event_wakeup(account_id: int, callback: Callable[[], None]) -> None:
    with _event_wakeups_lock:
        if _event_wakeups.get(int(account_id)) is callback:
            _event_wakeups.pop(int(account_id), None)


def _notify_event_wakeup(account_id: int) -> None:
    with _event_wakeups_lock:
        callback = _event_wakeups.get(int(account_id))
    if callback is not None:
        try:
            callback()
        except Exception:
            # Остановка цикла не делает сохранённый пакет ошибкой: очередь проверяется и по таймеру.
            pass


EVENT_CLASSES = {
    "NewMessageEvent": NewMessageEvent,
    "NewOrderEvent": NewOrderEvent,
    "OrderStatusChangedEvent": OrderStatusChangedEvent,
    "NewFeedbackEvent": NewFeedbackEvent,
}

RETRY_DELAYS = (1, 2, 5, 10, 20, 30, 60, 120, 300)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ClaimedEventTask:
    id: int
    account_id: int
    event_type: str
    stream_key: str
    payload_json: str
    priority: int
    attempts: int
    max_attempts: int


def _event_fields(event: Any) -> dict[str, Any]:
    if is_dataclass(event):
        return asdict(event)
    annotations = getattr(type(event), "__annotations__", {})
    if annotations:
        return {name: getattr(event, name, None) for name in annotations}
    return dict(vars(event))


def event_stream_key(event: Any) -> str:
    for attr in ("buyer", "username", "chat_name"):
        value = getattr(event, attr, None)
        if value not in (None, ""):
            return f"buyer:{str(value).strip().casefold()}"
    for attr in ("chat_id", "order_id"):
        value = getattr(event, attr, None)
        if value not in (None, ""):
            return f"{attr}:{value}"
    return f"type:{type(event).__name__}"


def event_priority(event: Any) -> int:
    if isinstance(event, (NewOrderEvent, NewMessageEvent)):
        return 0
    if isinstance(event, OrderStatusChangedEvent):
        return 5
    return 10


def event_max_attempts(event: Any) -> int:
    if isinstance(event, NewOrderEvent):
        return 20
    if isinstance(event, (NewMessageEvent, OrderStatusChangedEvent)):
        return 12
    return 8


def event_key(event: Any) -> str:
    if isinstance(event, NewMessageEvent):
        raw = f"message:{event.chat_id}:{event.message_id}"
    elif isinstance(event, NewOrderEvent):
        raw = f"order:{event.order_id}:{event.status}"
    elif isinstance(event, OrderStatusChangedEvent):
        raw = f"status:{event.order_id}:{event.old_status}:{event.new_status}"
    elif isinstance(event, NewFeedbackEvent):
        raw = f"feedback:{event.order_id}:{event.chat_id}"
    else:
        body = json.dumps(_event_fields(event), ensure_ascii=False, sort_keys=True, default=str)
        raw = f"{type(event).__name__}:{body}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"{type(event).__name__}:{digest}"


def serialize_event(event: Any, *, skip_auto_responses: bool) -> str:
    return json.dumps(
        {
            "event_type": type(event).__name__,
            "fields": _event_fields(event),
            "skip_auto_responses": bool(skip_auto_responses),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def deserialize_event(payload_json: str) -> tuple[Any, bool]:
    payload = json.loads(payload_json)
    event_type = str(payload["event_type"])
    event_class = EVENT_CLASSES.get(event_type)
    if event_class is None:
        raise ValueError(f"Unsupported durable event type: {event_type}")
    event = event_class(**dict(payload.get("fields") or {}))
    return event, bool(payload.get("skip_auto_responses", False))


def _store_runner_state(session, account_id: int, runner_state: dict) -> None:
    state = session.query(WorkerState).filter_by(account_id=account_id).first()
    if not state:
        state = WorkerState(account_id=account_id)
        session.add(state)
    state.last_chat_tag = runner_state.get("last_msg_tag")
    state.last_order_tag = runner_state.get("last_order_tag")
    known = runner_state.get("known_order_ids", {})
    state.known_order_ids = json.dumps(known) if known else None
    greeted = runner_state.get("greeted_chat_ids", [])
    state.greeted_chat_ids = json.dumps(greeted) if greeted else None
    chat_last_msg = runner_state.get("chat_last_msg", {})
    state.chat_last_msg = json.dumps(chat_last_msg) if chat_last_msg else None
    state.polled_at = utcnow()


def persist_polled_events(
    account_id: int,
    runner_state: dict,
    events: Iterable[Any],
    *,
    skip_auto_responses: bool,
    resume_paid_orders_from_checkpoint: bool = False,
    after_short_break: bool = False,
    answered_messages: frozenset[int] = frozenset(),
) -> int:
    # События и курсор сохраняются одной транзакцией.
    inserted = 0
    with get_session_sync() as session:
        _store_runner_state(session, int(account_id), runner_state)
        for event in events:
            key = event_key(event)
            exists = session.query(CoreEventTask.id).filter_by(
                account_id=int(account_id),
                event_key=key,
            ).first()
            if exists:
                continue
            session.add(CoreEventTask(
                account_id=int(account_id),
                event_key=key,
                event_type=type(event).__name__,
                stream_key=event_stream_key(event),
                payload_json=serialize_event(
                    event,
                    skip_auto_responses=_skip_auto_responses_for_event(
                        event,
                        skip_auto_responses=skip_auto_responses,
                        resume_paid_orders_from_checkpoint=(
                            resume_paid_orders_from_checkpoint
                        ),
                        after_short_break=after_short_break,
                        answered_messages=answered_messages,
                    ),
                ),
                priority=event_priority(event),
                status="queued",
                attempts=0,
                max_attempts=event_max_attempts(event),
                next_attempt_at=utcnow(),
            ))
            inserted += 1
    if inserted:
        _notify_event_wakeup(account_id)
    return inserted


def _skip_auto_responses_for_event(
    event: Any,
    *,
    skip_auto_responses: bool,
    resume_paid_orders_from_checkpoint: bool,
    after_short_break: bool = False,
    answered_messages: frozenset[int] = frozenset(),
) -> bool:
    # Заказ, оплаченный и подтверждённый во время перезапуска, приходит закрытым, но его ещё нужно выдать.
    if not skip_auto_responses:
        return False
    if isinstance(event, NewOrderEvent):
        status = str(getattr(event, "status", "") or "").strip().lower()
        return not resume_paid_orders_from_checkpoint or status not in {"paid", "closed"}
    if isinstance(event, NewMessageEvent) and event.message_id in answered_messages:
        return True
    return not after_short_break


def recover_running_tasks(account_id: int, reason: str = "worker restart") -> int:
    now = utcnow()
    with get_session_sync() as session:
        rows = session.query(CoreEventTask).filter_by(
            account_id=int(account_id),
            status="running",
        ).all()
        for row in rows:
            row.status = "retry"
            row.next_attempt_at = now
            row.lease_owner = None
            row.lease_until = None
            row.last_error = (reason or "worker restart")[:1000]
        return len(rows)


def claim_event_tasks(
    account_id: int,
    worker_id: str,
    *,
    limit: int = 8,
    lease_seconds: int = 900,
    event_types: tuple[str, ...] | None = None,
    recover_expired: bool = True,
) -> list[ClaimedEventTask]:
    now = utcnow()
    with get_session_sync() as session:
        if session.bind and session.bind.dialect.name == "postgresql":
            parameters = {
                "account_id": int(account_id), "worker_id": worker_id,
                "now": now, "lease_until": now + timedelta(seconds=max(60, int(lease_seconds))),
                "limit": max(1, int(limit)), "all_event_types": not bool(event_types),
                "event_types": list(event_types or ()),
            }
            if recover_expired:
                session.execute(text("""
                    UPDATE core_event_tasks SET status='retry', next_attempt_at=:now,
                        lease_owner=NULL, lease_until=NULL,
                        last_error='expired worker lease', updated_at=:now
                    WHERE account_id=:account_id AND status='running'
                      AND lease_until IS NOT NULL AND lease_until < :now
                """), parameters)
            rows = session.execute(text("""
                WITH picked AS (
                    SELECT id FROM core_event_tasks
                    WHERE account_id=:account_id AND status IN ('queued', 'retry')
                      AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
                      AND (:all_event_types OR event_type = ANY(CAST(:event_types AS text[])))
                    ORDER BY priority, created_at, id
                    LIMIT :limit FOR UPDATE SKIP LOCKED
                ), claimed AS (
                    UPDATE core_event_tasks AS task SET status='running',
                        attempts=COALESCE(task.attempts, 0)+1,
                        lease_owner=:worker_id, lease_until=:lease_until,
                        started_at=COALESCE(task.started_at, :now), updated_at=:now
                    FROM picked WHERE task.id=picked.id
                    RETURNING task.*
                )
                SELECT id, account_id, event_type, stream_key, payload_json,
                       priority, attempts, max_attempts
                FROM claimed ORDER BY priority, created_at, id
            """), parameters).mappings().all()
            return [ClaimedEventTask(**dict(row)) for row in rows]
        if recover_expired:
            stale = session.query(CoreEventTask).filter(
                CoreEventTask.account_id == int(account_id),
                CoreEventTask.status == "running",
                CoreEventTask.lease_until.is_not(None),
                CoreEventTask.lease_until < now,
            ).all()
            for row in stale:
                row.status = "retry"
                row.next_attempt_at = now
                row.lease_owner = None
                row.lease_until = None
                row.last_error = "expired worker lease"

        query = session.query(CoreEventTask).filter(
            CoreEventTask.account_id == int(account_id),
            CoreEventTask.status.in_(("queued", "retry")),
            or_(
                CoreEventTask.next_attempt_at.is_(None),
                CoreEventTask.next_attempt_at <= now,
            ),
        )
        if event_types:
            query = query.filter(CoreEventTask.event_type.in_(event_types))
        query = query.order_by(
            CoreEventTask.priority.asc(),
            CoreEventTask.created_at.asc(),
            CoreEventTask.id.asc(),
        ).limit(max(1, int(limit)))
        if session.bind and session.bind.dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        rows = query.all()
        claimed: list[ClaimedEventTask] = []
        for row in rows:
            row.status = "running"
            row.attempts = int(row.attempts or 0) + 1
            row.lease_owner = worker_id
            row.lease_until = now + timedelta(seconds=max(60, int(lease_seconds)))
            row.started_at = row.started_at or now
            claimed.append(ClaimedEventTask(
                id=int(row.id),
                account_id=int(row.account_id),
                event_type=str(row.event_type),
                stream_key=str(row.stream_key),
                payload_json=str(row.payload_json),
                priority=int(row.priority or 0),
                attempts=int(row.attempts or 0),
                max_attempts=int(row.max_attempts or 1),
            ))
        return claimed


def mark_event_done(task_id: int, worker_id: str) -> bool:
    with get_session_sync() as session:
        row = session.query(CoreEventTask).filter_by(id=int(task_id)).first()
        if not row or row.status != "running" or row.lease_owner != worker_id:
            return False
        row.status = "done"
        row.completed_at = utcnow()
        row.lease_owner = None
        row.lease_until = None
        row.last_error = None
        return True


def mark_event_failed(task_id: int, worker_id: str, error: BaseException) -> str:
    now = utcnow()
    with get_session_sync() as session:
        row = session.query(CoreEventTask).filter_by(id=int(task_id)).first()
        if not row or row.status != "running" or row.lease_owner != worker_id:
            return "lost_lease"
        row.last_error = f"{type(error).__name__}: {error}"[:4000]
        row.lease_owner = None
        row.lease_until = None
        if int(row.attempts or 0) >= int(row.max_attempts or 1):
            row.status = "dead"
            row.completed_at = now
            return "dead"
        row.status = "retry"
        delay_index = min(max(0, int(row.attempts or 1) - 1), len(RETRY_DELAYS) - 1)
        row.next_attempt_at = now + timedelta(seconds=RETRY_DELAYS[delay_index])
        return "retry"


def queue_metrics(account_id: int) -> dict[str, float | int]:
    now = utcnow()
    with get_session_sync() as session:
        depth, oldest, dead = session.query(
            func.count(CoreEventTask.id).filter(
                CoreEventTask.status.in_(("queued", "retry", "running")),
            ),
            func.min(CoreEventTask.created_at).filter(
                CoreEventTask.status.in_(("queued", "retry")),
            ),
            func.count(CoreEventTask.id).filter(CoreEventTask.status == "dead"),
        ).filter(
            CoreEventTask.account_id == int(account_id),
            CoreEventTask.status.in_(("queued", "retry", "running", "dead")),
        ).one()
    age = 0.0
    if oldest:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - oldest).total_seconds())
    return {"depth": int(depth), "oldest_age": age, "dead": int(dead)}


def update_worker_heartbeat(
    account_id: int,
    worker_name: str,
    worker_id: str,
    *,
    state: str,
    current_task_id: int | None = None,
    processed_total: int = 0,
    failed_total: int = 0,
    last_error: str | None = None,
) -> None:
    with get_session_sync() as session:
        if session.bind and session.bind.dialect.name == "postgresql":
            session.execute(text("""
                INSERT INTO core_worker_heartbeats
                    (account_id, worker_name, worker_id, state, current_task_id,
                     queue_depth, oldest_task_age_seconds, processed_total,
                     failed_total, last_error, last_seen_at, updated_at)
                SELECT :account_id, :worker_name, :worker_id, :state,
                       :current_task_id, q.depth,
                       GREATEST(0, COALESCE(EXTRACT(EPOCH FROM (:now - q.oldest)), 0)),
                       :processed_total, :failed_total, :last_error, :now, :now
                FROM (
                    SELECT COUNT(*) AS depth,
                           MIN(created_at) FILTER (WHERE status IN ('queued', 'retry')) AS oldest
                    FROM core_event_tasks
                    WHERE account_id = :account_id
                      AND status IN ('queued', 'retry', 'running')
                ) AS q
                ON CONFLICT (account_id, worker_name) DO UPDATE SET
                    worker_id = EXCLUDED.worker_id,
                    state = EXCLUDED.state,
                    current_task_id = EXCLUDED.current_task_id,
                    queue_depth = EXCLUDED.queue_depth,
                    oldest_task_age_seconds = EXCLUDED.oldest_task_age_seconds,
                    processed_total = EXCLUDED.processed_total,
                    failed_total = EXCLUDED.failed_total,
                    last_error = EXCLUDED.last_error,
                    last_seen_at = EXCLUDED.last_seen_at,
                    updated_at = EXCLUDED.updated_at
            """), {
                "account_id": int(account_id), "worker_name": worker_name,
                "worker_id": worker_id, "state": state,
                "current_task_id": current_task_id,
                "processed_total": int(processed_total), "failed_total": int(failed_total),
                "last_error": last_error[:4000] if last_error else None, "now": utcnow(),
            })
            return
    metrics = queue_metrics(account_id)
    with get_session_sync() as session:
        row = session.query(CoreWorkerHeartbeat).filter_by(
            account_id=int(account_id),
            worker_name=worker_name,
        ).first()
        if not row:
            row = CoreWorkerHeartbeat(
                account_id=int(account_id),
                worker_name=worker_name,
                worker_id=worker_id,
            )
            session.add(row)
        row.worker_id = worker_id
        row.state = state
        row.current_task_id = current_task_id
        row.queue_depth = int(metrics["depth"])
        row.oldest_task_age_seconds = float(metrics["oldest_age"])
        row.processed_total = int(processed_total)
        row.failed_total = int(failed_total)
        row.last_error = last_error[:4000] if last_error else None
        row.last_seen_at = utcnow()


def prune_completed_tasks(days: int = 30) -> int:
    cutoff = utcnow() - timedelta(days=max(1, int(days)))
    with get_session_sync() as session:
        return int(session.query(CoreEventTask).filter(
            CoreEventTask.status == "done",
            CoreEventTask.completed_at < cutoff,
        ).delete(synchronize_session=False) or 0)
