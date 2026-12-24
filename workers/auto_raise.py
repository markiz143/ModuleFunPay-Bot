import hashlib
import json
import logging
import math
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Optional

from database.models import (
    AccountSettings,
    AutoRaiseCategoryState,
    RaiseLog,
    WorkerState,
)
from database.session import get_session_sync
from funpay_api.account import Account
from funpay_api.exceptions import RequestCancelled
from services.async_runtime import run_background, sleep_or_stop
from services.redis_locks import redis_lock_async
from workers.event_handlers import _now_msk
from workers.notification_formatter import format_lot_raised_notification
from workers.notification_sender import send_notification

logger = logging.getLogger("workers.auto_raise")

_CATEGORY_REFRESH_SECONDS = 600
_SUCCESS_RECHECK_SECONDS = 600
_REQUEST_INTERVAL_SECONDS = 0
_CATEGORY_ERROR_RETRY_SECONDS = 300
_MIN_LOOP_SLEEP_SECONDS = 5
_MAX_CATEGORIES_PER_PASS = 12
_RATE_LIMIT_BACKOFF_SECONDS = (300, 900, 1800)
_SCHEDULE_GRACE_SECONDS = 5
_HTTP_RATE_LIMIT_STATUS = 429


async def auto_raise_loop(
    manager,
    account_id: int,
    fp_account: Account,
    user_id: int,
    stop_event: threading.Event,
):
    logger.info(f"[{account_id}] AutoRaise запущен для {fp_account.username}")

    try:
        while not stop_event.is_set():
            try:
                # Две копии не должны поднимать один аккаунт.
                async with redis_lock_async(f"worker:{account_id}:raise", ttl=900) as acquired:
                    if not acquired:
                        logger.debug(f"[{account_id}] raise: lock занят, skip")
                        wait_seconds = 60
                    else:
                        wait_seconds = await run_background(
                            account_id,
                            _one_iteration_sync,
                            manager, account_id, fp_account, user_id, stop_event,
                            stop_event=stop_event,
                        )
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка в цикле автоподнятия: {e}", exc_info=True)
                wait_seconds = 60

            wait_seconds = wait_seconds if wait_seconds and wait_seconds > 0 else 60
            if await sleep_or_stop(stop_event, wait_seconds):
                break
    finally:
        logger.info(f"[{account_id}] AutoRaise остановлен")


def _aware(value: Optional[datetime], now: datetime) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None and now.tzinfo is not None:
        return value.replace(tzinfo=now.tzinfo)
    return value


def _seconds_until(target: datetime, now: datetime) -> int:
    target = _aware(target, now) or now
    return max(
        _MIN_LOOP_SLEEP_SECONDS,
        math.ceil((target - now).total_seconds()),
    )


def _is_rate_limit_error(error: Exception | str) -> bool:
    message = str(error).casefold()
    return bool(
        getattr(error, "status_code", None) == _HTTP_RATE_LIMIT_STATUS
        or re.search(r"(?:^|\D)429(?:\D|$)", message)
        or "rate limit" in message
        or "too many requests" in message
    )


def _response_wait_seconds(
    value: Any,
    *,
    fallback: int,
    zero_is_fallback: bool = False,
) -> int:
    try:
        numeric_value = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(numeric_value):
        return fallback
    wait_seconds = math.ceil(numeric_value)
    if wait_seconds < 0 or (zero_is_fallback and wait_seconds == 0):
        return fallback
    return wait_seconds


def _success_wait_seconds(value: Any) -> int:
    if value is None:
        return _SUCCESS_RECHECK_SECONDS
    fallback = max(0, _SUCCESS_RECHECK_SECONDS - _SCHEDULE_GRACE_SECONDS)
    return (
        _response_wait_seconds(
            value,
            fallback=fallback,
            zero_is_fallback=True,
        )
        + _SCHEDULE_GRACE_SECONDS
    )


def _worker_state(session, account_id: int) -> WorkerState:
    state = session.query(WorkerState).filter_by(account_id=account_id).first()
    if state is None:
        state = WorkerState(account_id=account_id)
        session.add(state)
        session.flush()
    return state


def _category_payload(category: dict[str, Any]) -> Optional[dict[str, Any]]:
    game_id = int(category["game_id"])
    subcategory_ids = sorted({
        int(value)
        for value in (category.get("subcategory_ids") or [])
    })
    if not subcategory_ids:
        return None

    identity = f"{game_id}:{','.join(map(str, subcategory_ids))}"
    raw_lots_count = category.get("lots_count")
    lots_count = (
        len(subcategory_ids)
        if raw_lots_count is None
        else max(0, int(raw_lots_count))
    )
    return {
        "category_key": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        "game_id": game_id,
        "subcategory_ids": subcategory_ids,
        "category_name": str(category.get("title") or game_id)[:500],
        "lots_count": lots_count,
    }


def _sync_category_schedule(
    account_id: int,
    categories: list[dict[str, Any]],
    now: datetime,
) -> int:
    with get_session_sync() as session:
        existing = {
            row.category_key: row
            for row in session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id)
            .all()
        }
        seen: set[str] = set()

        for category in categories:
            try:
                payload = _category_payload(category)
            except (KeyError, TypeError, ValueError) as error:
                logger.warning(
                    "[%s] Пропущена некорректная категория FunPay: %s",
                    account_id,
                    error,
                )
                continue
            if payload is None:
                continue

            key = payload["category_key"]
            seen.add(key)
            row = existing.get(key)
            if row is None:
                row = AutoRaiseCategoryState(
                    account_id=account_id,
                    category_key=key,
                    next_attempt_at=now,
                )
                session.add(row)
            row.game_id = payload["game_id"]
            row.subcategory_ids = json.dumps(
                payload["subcategory_ids"],
                separators=(",", ":"),
            )
            row.category_name = payload["category_name"]
            row.lots_count = payload["lots_count"]

        for key, row in existing.items():
            if key not in seen:
                session.delete(row)

        state = _worker_state(session, account_id)
        state.auto_raise_categories_synced_at = now
        return len(seen)


def _schedule_snapshot(account_id: int, now: datetime) -> list[dict[str, Any]]:
    with get_session_sync() as session:
        rows = (
            session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id)
            .all()
        )
        result = []
        for row in rows:
            due_at = _aware(row.next_attempt_at, now)
            if due_at is not None and due_at > now:
                continue
            try:
                subcategory_ids = [
                    int(value)
                    for value in json.loads(row.subcategory_ids)
                ]
            except (TypeError, ValueError, json.JSONDecodeError):
                subcategory_ids = []
            if not subcategory_ids:
                continue
            result.append({
                "category_key": row.category_key,
                "game_id": row.game_id,
                "subcategory_ids": subcategory_ids,
                "category_name": row.category_name,
                "lots_count": row.lots_count,
                "due_at": due_at,
            })
        result.sort(key=lambda item: item["due_at"] or now)
        return result


def _record_category_result(
    account_id: int,
    category_key: str,
    now: datetime,
    *,
    result: str,
    wait_seconds: int,
    raised_count: int = 0,
) -> None:
    with get_session_sync() as session:
        row = (
            session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id, category_key=category_key)
            .first()
        )
        if row is None:
            return

        row.last_attempt_at = now
        row.last_result = result
        row.last_wait_seconds = wait_seconds
        row.next_attempt_at = now + timedelta(seconds=wait_seconds)

        state = _worker_state(session, account_id)

        if result == "raised":
            row.last_raise_at = now
            state.last_raise_time = now
            session.add(RaiseLog(
                account_id=account_id,
                category_name=row.category_name,
                lots_raised=raised_count,
                lots_skipped=0,
            ))


def _record_rate_limit(
    account_id: int,
    category_key: Optional[str],
    now: datetime,
) -> int:
    with get_session_sync() as session:
        state = _worker_state(session, account_id)
        streak = max(0, int(state.auto_raise_rate_limit_streak or 0)) + 1
        backoff = _RATE_LIMIT_BACKOFF_SECONDS[
            min(streak - 1, len(_RATE_LIMIT_BACKOFF_SECONDS) - 1)
        ]
        until = now + timedelta(seconds=backoff)
        state.auto_raise_rate_limit_streak = streak
        state.auto_raise_rate_limit_until = until
        state.next_raise_time = until

        if category_key:
            row = (
                session.query(AutoRaiseCategoryState)
                .filter_by(account_id=account_id, category_key=category_key)
                .first()
            )
            if row is not None:
                row.last_attempt_at = now
                row.last_result = "rate_limited"
                row.last_wait_seconds = backoff
                row.next_attempt_at = until
        return backoff


def _clear_rate_limit(account_id: int) -> None:
    with get_session_sync() as session:
        state = _worker_state(session, account_id)
        state.auto_raise_rate_limit_until = None
        state.auto_raise_rate_limit_streak = 0


def _finalize_schedule(
    account_id: int,
    now: datetime,
) -> tuple[int, Optional[datetime]]:
    with get_session_sync() as session:
        state = _worker_state(session, account_id)
        rate_limit_until = _aware(state.auto_raise_rate_limit_until, now)
        if rate_limit_until is not None and rate_limit_until > now:
            state.next_raise_time = rate_limit_until
            return _seconds_until(rate_limit_until, now), rate_limit_until

        rows = (
            session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id)
            .all()
        )
        due_times = [
            _aware(row.next_attempt_at, now) or now
            for row in rows
        ]
        next_due = min(due_times) if due_times else None
        state.next_raise_time = next_due

        synced_at = _aware(state.auto_raise_categories_synced_at, now)
        next_sync = (
            synced_at + timedelta(seconds=_CATEGORY_REFRESH_SECONDS)
            if synced_at is not None
            else now
        )
        wake_at = min(
            target
            for target in (next_due, next_sync)
            if target is not None
        )
        return _seconds_until(wake_at, now), next_due


def _one_iteration_sync(
    manager,
    account_id: int,
    fp_account: Account,
    user_id: int,
    stop_event: threading.Event,
) -> Optional[int]:
    now = _now_msk()
    with get_session_sync() as session:
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        state = _worker_state(session, account_id)
        if not settings or not settings.auto_raise_enabled:
            state.next_raise_time = None
            state.auto_raise_rate_limit_until = None
            state.auto_raise_rate_limit_streak = 0
            return 30

        rate_limit_until = _aware(state.auto_raise_rate_limit_until, now)
        if rate_limit_until is not None and rate_limit_until > now:
            state.next_raise_time = rate_limit_until
            return _seconds_until(rate_limit_until, now)

        category_count = (
            session.query(AutoRaiseCategoryState)
            .filter_by(account_id=account_id)
            .count()
        )
        synced_at = _aware(state.auto_raise_categories_synced_at, now)
        should_sync = (
            category_count == 0
            or synced_at is None
            or (now - synced_at).total_seconds() >= _CATEGORY_REFRESH_SECONDS
        )

    if should_sync:
        try:
            categories = fp_account.get_categories()
        except Exception as error:
            if _is_rate_limit_error(error):
                backoff = _record_rate_limit(account_id, None, now)
                logger.warning(
                    "[%s] FunPay ограничил обновление категорий, пауза %sс",
                    account_id,
                    backoff,
                )
                return backoff
            logger.error("[%s] Ошибка получения категорий: %s", account_id, error)
            return 60

        category_count = _sync_category_schedule(account_id, categories or [], now)
        if category_count == 0:
            logger.info("[%s] Нет категорий для поднятия", account_id)
            wait, _ = _finalize_schedule(account_id, now)
            return wait

    due_categories = _schedule_snapshot(account_id, now)[:_MAX_CATEGORIES_PER_PASS]
    total_raised = 0
    total_skipped = 0
    request_sent = False
    rate_limited = False

    for category in due_categories:
        if stop_event.is_set():
            break
        if request_sent and stop_event.wait(_REQUEST_INTERVAL_SECONDS):
            break
        request_sent = True

        category_key = category["category_key"]
        cat_title = category["category_name"]
        subcategory_ids = category["subcategory_ids"]
        try:
            response = fp_account.raise_lots(
                category["game_id"],
                subcategory_ids,
            )
        except RequestCancelled:
            logger.info("[%s] Автоподнятие %s прервано остановкой службы", account_id, cat_title)
            break
        except Exception as error:
            if _is_rate_limit_error(error):
                backoff = _record_rate_limit(account_id, category_key, _now_msk())
                rate_limited = True
                logger.warning(
                    "[%s] FunPay ограничил автоподнятие, пауза %sс",
                    account_id,
                    backoff,
                )
                break

            attempted_at = _now_msk()
            _record_category_result(
                account_id,
                category_key,
                attempted_at,
                result="error",
                wait_seconds=_CATEGORY_ERROR_RETRY_SECONDS,
            )
            total_skipped += len(subcategory_ids)
            logger.error("[%s] Ошибка поднятия %s: %s", account_id, cat_title, error)
            continue

        attempted_at = _now_msk()
        if not isinstance(response, dict):
            _record_category_result(
                account_id,
                category_key,
                attempted_at,
                result="error",
                wait_seconds=_CATEGORY_ERROR_RETRY_SECONDS,
            )
            total_skipped += len(subcategory_ids)
            logger.error(
                "[%s] Некорректный ответ поднятия %s: %r",
                account_id,
                cat_title,
                response,
            )
            continue

        error_text = str(response.get("error") or "")
        if _is_rate_limit_error(error_text):
            backoff = _record_rate_limit(account_id, category_key, attempted_at)
            rate_limited = True
            logger.warning(
                "[%s] FunPay ограничил автоподнятие, пауза %sс",
                account_id,
                backoff,
            )
            break

        if response.get("success"):
            raised_count = max(0, int(category["lots_count"]))
            _record_category_result(
                account_id,
                category_key,
                attempted_at,
                result="raised",
                wait_seconds=_success_wait_seconds(response.get("wait_time")),
                raised_count=raised_count,
            )
            total_raised += raised_count
            logger.info("[%s] Подняты лоты: %s", account_id, cat_title)
            continue

        reported_wait = _response_wait_seconds(
            response.get("wait_time"),
            fallback=_CATEGORY_ERROR_RETRY_SECONDS,
        )
        wait_seconds = reported_wait + _SCHEDULE_GRACE_SECONDS
        _record_category_result(
            account_id,
            category_key,
            attempted_at,
            result="waiting",
            wait_seconds=wait_seconds,
        )
        total_skipped += len(subcategory_ids)
        logger.info(
            "[%s] %s: ожидание %sс (FunPay: %s)",
            account_id,
            cat_title,
            wait_seconds,
            error_text,
        )

    if request_sent and not rate_limited and not stop_event.is_set():
        _clear_rate_limit(account_id)

    finished_at = _now_msk()
    wait_seconds, next_due = _finalize_schedule(account_id, finished_at)

    if total_raised > 0:
        next_raise_minutes = max(
            1,
            math.ceil(
                ((_aware(next_due, finished_at) or finished_at) - finished_at)
                .total_seconds()
                / 60
            ),
        )
        from services.timezone_defaults import account_timezone

        shown_at = finished_at.astimezone(account_timezone(account_id))
        date_str = shown_at.strftime("%d.%m.%Y")
        time_str = shown_at.strftime("%H:%M")
        text_detailed, kb_detailed = format_lot_raised_notification(
            account_name=fp_account.username,
            lots_raised=total_raised,
            lots_skipped=total_skipped,
            next_raise_minutes=next_raise_minutes,
            date_str=date_str,
            time_str=time_str,
            is_brief=False,
        )
        text_brief, kb_brief = format_lot_raised_notification(
            account_name=fp_account.username,
            lots_raised=total_raised,
            lots_skipped=total_skipped,
            next_raise_minutes=next_raise_minutes,
            date_str=date_str,
            time_str=time_str,
            is_brief=True,
        )
        send_notification(
            manager.bot,
            user_id,
            account_id,
            "lot_raised",
            text_detailed,
            text_brief,
            kb_detailed,
            kb_brief,
        )

    logger.info("[%s] Следующая проверка через %sс", account_id, wait_seconds)
    return wait_seconds
