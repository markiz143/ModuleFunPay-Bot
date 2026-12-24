from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError

from database.models import FunPayChatOutbox
from database.session import get_session_sync

logger = logging.getLogger("workers.funpay_chat_outbox")
_IDLE_SECONDS = 2.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _sessions(session_factory: Any | None) -> Any:
    return session_factory or get_session_sync


def _retry_delay(attempts: int) -> int:
    schedule = (2, 5, 10, 30, 60, 120, 300)
    return schedule[min(max(1, int(attempts)) - 1, len(schedule) - 1)]


def _history(fp_account: Any, chat_id: str) -> list[dict[str, Any]]:
    payload = fp_account.get_chat_history(chat_id)
    return list(payload.get("messages") or [])


def _latest_message_id(messages: list[dict[str, Any]]) -> int:
    ids = []
    for message in messages:
        try:
            ids.append(int(message.get("id") or 0))
        except (TypeError, ValueError):
            continue
    return max(ids, default=0)


def _delivered_message_id(
    fp_account: Any,
    messages: list[dict[str, Any]],
    message_text: str,
    baseline_message_id: int,
) -> int | None:
    account_user_id = getattr(fp_account, "id", None)
    for message in messages:
        try:
            message_id = int(message.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if message_id <= baseline_message_id:
            continue
        if account_user_id is not None and message.get("author_id") != account_user_id:
            continue
        if str(message.get("text") or "") == message_text:
            return message_id
    return None


def enqueue_chat_message(
    fp_account: Any,
    account_id: int,
    chat_id: str | int,
    delivery_key: str,
    message_text: str,
    *,
    session_factory: Any | None = None,
) -> int:
    # Запоминаем последнее сообщение чата до отправки.
    normalized_key = str(delivery_key).strip()[:255]
    normalized_text = str(message_text).strip()
    if not normalized_key:
        raise ValueError("delivery_key is required")
    if not normalized_text:
        raise ValueError("message_text is required")

    with _sessions(session_factory)() as session:
        existing = session.query(FunPayChatOutbox).filter_by(
            account_id=account_id,
            delivery_key=normalized_key,
        ).first()
        if existing is not None:
            return int(existing.id)

    baseline = None
    history_error = None
    try:
        baseline = _latest_message_id(_history(fp_account, str(chat_id)))
    except Exception as error:
        history_error = error

    now = _utcnow()
    row = FunPayChatOutbox(
        account_id=account_id,
        chat_id=str(chat_id),
        delivery_key=normalized_key,
        message_text=normalized_text,
        status="pending",
        attempts=0,
        baseline_message_id=baseline,
        next_attempt_at=now if baseline is not None else now + timedelta(seconds=2),
        last_error=(
            f"initial chat history unavailable: {history_error}"[:2000]
            if history_error is not None
            else None
        ),
    )
    try:
        with _sessions(session_factory)() as session:
            session.add(row)
            session.commit()
            return int(row.id)
    except IntegrityError:
        with _sessions(session_factory)() as session:
            existing = session.query(FunPayChatOutbox).filter_by(
                account_id=account_id,
                delivery_key=normalized_key,
            ).one()
            return int(existing.id)


def _claim(
    account_id: int,
    *,
    outbox_id: int | None = None,
    session_factory: Any | None = None,
) -> dict[str, Any] | None:
    now = _utcnow()
    with _sessions(session_factory)() as session:
        if session.bind and session.bind.dialect.name == "postgresql":
            ready = session.execute(text("""
                SELECT id FROM funpay_chat_outbox
                WHERE account_id=:account_id AND status='pending'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
                  AND (:any_id OR id=:outbox_id)
                LIMIT 1
            """), {"account_id": account_id, "now": now,
                   "any_id": outbox_id is None, "outbox_id": outbox_id or 0}).first()
            if ready is None:
                return None
        query = session.query(FunPayChatOutbox).filter(
            FunPayChatOutbox.account_id == account_id,
            FunPayChatOutbox.status == "pending",
            or_(
                FunPayChatOutbox.next_attempt_at.is_(None),
                FunPayChatOutbox.next_attempt_at <= now,
            ),
        )
        if outbox_id is not None:
            query = query.filter(FunPayChatOutbox.id == outbox_id)
        row = query.order_by(
            FunPayChatOutbox.next_attempt_at.asc(),
            FunPayChatOutbox.id.asc(),
        ).first()
        if row is None:
            return None
        attempts = int(row.attempts or 0) + 1
        claimed = session.query(FunPayChatOutbox).filter(
            FunPayChatOutbox.id == row.id,
            FunPayChatOutbox.status == "pending",
        ).update(
            {
                FunPayChatOutbox.status: "sending",
                FunPayChatOutbox.attempts: attempts,
                FunPayChatOutbox.updated_at: now,
            },
            synchronize_session=False,
        )
        if not claimed:
            session.rollback()
            return None
        snapshot = {
            "id": int(row.id),
            "chat_id": str(row.chat_id),
            "message_text": str(row.message_text),
            "delivery_key": str(row.delivery_key),
            "attempts": attempts,
            "baseline_message_id": row.baseline_message_id,
        }
        session.commit()
        return snapshot


def _finish(
    outbox_id: int,
    *,
    status: str,
    error: BaseException | str | None = None,
    sent_message_id: int | None = None,
    baseline_message_id: int | None = None,
    session_factory: Any | None = None,
) -> None:
    now = _utcnow()
    with _sessions(session_factory)() as session:
        row = session.get(FunPayChatOutbox, outbox_id)
        if row is None:
            return
        row.status = status
        row.last_error = str(error)[:2000] if error else None
        if baseline_message_id is not None:
            row.baseline_message_id = baseline_message_id
        if status == "sent":
            row.sent_at = now
            row.sent_message_id = sent_message_id
            row.next_attempt_at = None
        else:
            row.next_attempt_at = now + timedelta(seconds=_retry_delay(row.attempts))
        session.commit()


def _is_sent(outbox_id: int, session_factory: Any | None = None) -> bool:
    with _sessions(session_factory)() as session:
        row = session.get(FunPayChatOutbox, outbox_id)
        return bool(row is not None and row.status == "sent")


def deliver_chat_message(
    fp_account: Any,
    account_id: int,
    *,
    outbox_id: int | None = None,
    session_factory: Any | None = None,
) -> bool | None:
    if outbox_id is not None and _is_sent(outbox_id, session_factory):
        return True
    item = _claim(
        account_id,
        outbox_id=outbox_id,
        session_factory=session_factory,
    )
    if item is None:
        return None

    baseline = item["baseline_message_id"]
    if baseline is None:
        try:
            baseline = _latest_message_id(_history(fp_account, item["chat_id"]))
        except Exception as error:
            _finish(
                item["id"],
                status="pending",
                error=error,
                session_factory=session_factory,
            )
            return False
        _finish(
            item["id"],
            status="pending",
            baseline_message_id=baseline,
            error="chat high-water captured; delivery will retry",
            session_factory=session_factory,
        )
        return False

    try:
        messages = _history(fp_account, item["chat_id"])
        delivered_id = _delivered_message_id(
            fp_account,
            messages,
            item["message_text"],
            int(baseline),
        )
        if delivered_id is not None:
            _finish(
                item["id"],
                status="sent",
                sent_message_id=delivered_id,
                session_factory=session_factory,
            )
            return True

        result = fp_account.send_message(
            item["chat_id"],
            item["message_text"],
            is_bot=True,
        )
        sent_id = result.get("message_id") if isinstance(result, dict) else None
        _finish(
            item["id"],
            status="sent",
            sent_message_id=int(sent_id) if sent_id is not None else None,
            session_factory=session_factory,
        )
    except Exception as error:
        # FunPay мог принять сообщение до обрыва: сначала проверяем чат.
        try:
            messages = _history(fp_account, item["chat_id"])
            delivered_id = _delivered_message_id(
                fp_account,
                messages,
                item["message_text"],
                int(baseline),
            )
        except Exception:
            delivered_id = None
        if delivered_id is not None:
            _finish(
                item["id"],
                status="sent",
                sent_message_id=delivered_id,
                session_factory=session_factory,
            )
            return True
        _finish(
            item["id"],
            status="pending",
            error=error,
            session_factory=session_factory,
        )
        logger.warning(
            "[%s] FunPay chat delivery %s failed on attempt %s; retry in %ss: %s",
            account_id,
            item["delivery_key"],
            item["attempts"],
            _retry_delay(item["attempts"]),
            error,
        )
        return False
    else:
        return True


def send_chat_message_reliably(
    fp_account: Any,
    account_id: int,
    chat_id: str | int,
    delivery_key: str,
    message_text: str,
    *,
    session_factory: Any | None = None,
) -> None:
    outbox_id = enqueue_chat_message(
        fp_account,
        account_id,
        chat_id,
        delivery_key,
        message_text,
        session_factory=session_factory,
    )
    if deliver_chat_message(
        fp_account,
        account_id,
        outbox_id=outbox_id,
        session_factory=session_factory,
    ) is not True:
        raise RuntimeError(
            f"FunPay message {delivery_key} queued for automatic retry"
        )


def recover_sending_messages(
    account_id: int,
    session_factory: Any | None = None,
) -> int:
    now = _utcnow()
    with _sessions(session_factory)() as session:
        recovered = session.query(FunPayChatOutbox).filter(
            FunPayChatOutbox.account_id == account_id,
            FunPayChatOutbox.status == "sending",
        ).update(
            {
                FunPayChatOutbox.status: "pending",
                FunPayChatOutbox.next_attempt_at: now,
                FunPayChatOutbox.last_error: "delivery worker restarted",
            },
            synchronize_session=False,
        )
        session.commit()
        return int(recovered or 0)


async def funpay_chat_outbox_loop(
    manager: Any,
    account_id: int,
    fp_account: Any,
    user_id: int,
    stop_event: Any,
) -> None:
    del manager, user_id
    while not stop_event.is_set():
        try:
            recovered = await asyncio.to_thread(recover_sending_messages, account_id)
            if recovered:
                logger.info(
                    "[%s] Recovered %s FunPay chat deliveries",
                    account_id,
                    recovered,
                )
            break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "[%s] Failed to recover FunPay chat deliveries; retrying",
                account_id,
            )
            await asyncio.sleep(_IDLE_SECONDS)

    logger.info("[%s] FunPay chat retry worker started", account_id)
    while not stop_event.is_set():
        try:
            processed = await asyncio.to_thread(
                deliver_chat_message,
                fp_account,
                account_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Сбой не останавливает отправку: запись вернётся в очередь, дубль отсечёт проверка чата.
            logger.exception(
                "[%s] FunPay chat delivery worker failed; retrying",
                account_id,
            )
            try:
                await asyncio.to_thread(recover_sending_messages, account_id)
            except Exception:
                logger.exception(
                    "[%s] Failed to release claimed FunPay chat deliveries",
                    account_id,
                )
            await asyncio.sleep(_IDLE_SECONDS)
            continue
        await asyncio.sleep(0 if processed is not None else _IDLE_SECONDS)
