from __future__ import annotations

import logging
from datetime import datetime, timezone

from database.models import AccountStatus, FunPayAccount, WorkerState
from database.session import get_session_sync
from funpay_api.exceptions import AuthenticationError
from services.account_errors import describe_account_error

logger = logging.getLogger("workers.account_health")


def is_definitive_account_error(error: Exception | str) -> bool:
    raw = str(error or "").lower()
    return (
        isinstance(error, AuthenticationError)
        or "golden_key" in raw
        or "невалид" in raw
    )


def is_self_healing_error(error: Exception | str) -> bool:
    raw = str(error or "").lower()
    return (
        "429" in raw
        or "rate limit" in raw
        or "too many requests" in raw
        or "обновите страницу" in raw
        or ("cookie" in raw and any(word in raw for word in ("устар", "отсутств", "required")))
    )


def mark_account_available(account_id: int, *, bot=None, user_id: int | None = None,
                           account_name: str | None = None) -> bool:
    now_utc = datetime.now(timezone.utc)
    was_down = False
    proxy_was_down = False
    proxy_down_since = None
    with get_session_sync() as session:
        acc = (
            session.query(FunPayAccount)
            .filter_by(id=account_id)
            .with_for_update()
            .first()
        )
        if acc:
            was_down = acc.status == AccountStatus.ERROR
            account_name = acc.username or account_name
            acc.status = AccountStatus.ACTIVE
            acc.status_message = None
            acc.last_checked_at = now_utc

        state = session.query(WorkerState).filter_by(account_id=account_id).first()
        if state:
            proxy_was_down = bool(state.proxy_was_down)
            proxy_down_since = state.proxy_down_since
            state.proxy_was_down = False
            state.proxy_down_since = None

    if was_down and bot is not None and user_id:
        _notify_restored(bot, user_id, account_id, account_name or f"account_{account_id}",
                         proxy_was_down=proxy_was_down, proxy_down_since=proxy_down_since)
    return was_down


def _notify_restored(bot, user_id: int, account_id: int, account_name: str, *,
                     proxy_was_down: bool, proxy_down_since) -> None:
    try:
        from services.timezone_defaults import account_now
        from workers.notification_formatter import (
            format_account_restored_notification,
            format_proxy_restored_notification,
        )
        from workers.notification_sender import send_notification

        now = account_now(account_id)
        downtime = 0
        if proxy_was_down and proxy_down_since is not None:
            since = proxy_down_since if proxy_down_since.tzinfo else proxy_down_since.replace(tzinfo=timezone.utc)
            downtime = max(0, int((datetime.now(timezone.utc) - since).total_seconds() // 60))
        formatter = format_proxy_restored_notification if proxy_was_down else format_account_restored_notification
        event_type = "proxy_restored" if proxy_was_down else "account_restored"
        texts = [
            formatter(account_name=account_name, downtime_minutes=downtime, date_str=now.strftime("%d.%m.%Y"),
                      time_str=now.strftime("%H:%M"), is_brief=brief)
            for brief in (False, True)
        ]
        send_notification(bot, user_id, account_id, event_type,
                          texts[0][0], texts[1][0], texts[0][1], texts[1][1])
    except Exception as error:
        logger.error(f"[{account_id}] Ошибка отправки уведомления о восстановлении аккаунта: {error}")


def mark_account_unavailable(
    *,
    account_id: int,
    user_id: int,
    account_name: str,
    bot,
    error: Exception | str,
    workers_stopped: bool = True,
) -> str:
    event_type, reason = describe_account_error(error)
    should_notify = False
    now_utc = datetime.now(timezone.utc)

    with get_session_sync() as session:
        # Одновременные сбои воркеров: уведомляет только один.
        acc = (
            session.query(FunPayAccount)
            .filter_by(id=account_id)
            .with_for_update()
            .first()
        )
        if acc:
            account_name = acc.username or account_name
            should_notify = acc.status != AccountStatus.ERROR
            acc.status = AccountStatus.ERROR
            acc.status_message = reason
            acc.last_checked_at = now_utc

        state = session.query(WorkerState).filter_by(account_id=account_id).first()
        if not state:
            state = WorkerState(account_id=account_id)
            session.add(state)
        # Временный сбой прокси: воркеры живы, не помечать их остановленными.
        if workers_stopped:
            state.is_running = False
        if event_type == "proxy_down":
            state.proxy_was_down = True
            if not state.proxy_down_since:
                state.proxy_down_since = now_utc

    logger.warning(f"[{account_id}] Аккаунт помечен как ERROR: {reason}")

    if bot and should_notify:
        try:
            from workers.notification_formatter import (
                format_account_down_notification,
                format_proxy_down_notification,
            )
            from workers.notification_sender import send_notification

            from services.timezone_defaults import account_now

            now = account_now(account_id)
            date_str = now.strftime("%d.%m.%Y")
            time_str = now.strftime("%H:%M")

            formatter = (
                format_proxy_down_notification
                if event_type == "proxy_down"
                else format_account_down_notification
            )
            text_detailed, kb_detailed = formatter(
                account_name=account_name,
                reason=reason,
                date_str=date_str,
                time_str=time_str,
                is_brief=False,
            )
            text_brief, kb_brief = formatter(
                account_name=account_name,
                reason=reason,
                date_str=date_str,
                time_str=time_str,
                is_brief=True,
            )
            send_notification(
                bot,
                user_id,
                account_id,
                event_type,
                text_detailed,
                text_brief,
                kb_detailed,
                kb_brief,
            )
        except Exception as notif_err:
            logger.error(f"[{account_id}] Ошибка отправки уведомления о проблеме аккаунта: {notif_err}")

    return reason
