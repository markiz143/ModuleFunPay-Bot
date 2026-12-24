from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from sqlalchemy import text

from database.models import AccountSettings
from database.session import get_session_sync
from services.redis_locks import redis_lock


logger = logging.getLogger("services.vacation_control")
_last_known_pause_state: dict[int, bool] = {}
_VACATION_LOT_RESTORE_BATCH_SIZE = 10


def _saved_lot_ids(raw_value: str | None) -> list[int]:
    try:
        value = json.loads(raw_value or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for lot_id in value:
        try:
            parsed = int(lot_id)
        except (TypeError, ValueError):
            continue
        if parsed > 0 and parsed not in result:
            result.append(parsed)
    return result


def vacation_automations_paused(account_id: int) -> bool:
    account_id = int(account_id)
    try:
        with get_session_sync() as session:
            settings = session.execute(
                text("SELECT vacation_enabled, vacation_pause_automations "
                     "FROM account_settings WHERE account_id = :account_id LIMIT 1"),
                {"account_id": account_id},
            ).first()
            paused = bool(
                settings
                and settings.vacation_enabled
                and settings.vacation_pause_automations
            )
    except Exception as error:
        logger.debug(
            "[%s] Vacation state lookup failed; using last known state: %s",
            account_id,
            error,
        )
        return _last_known_pause_state.get(account_id, False)
    _last_known_pause_state[account_id] = paused
    return paused


_NOT_PAUSED_TTL_SEC = 2.0
_not_paused_until: dict[int, float] = {}


def invalidate_vacation_cache(account_id: int | None = None) -> None:
    if account_id is None:
        _not_paused_until.clear()
    else:
        _not_paused_until.pop(int(account_id), None)


async def wait_for_vacation_resume(
    account_id: int,
    *,
    stop_event: Any | None = None,
    poll_interval: float = 1.0,
) -> bool:
    key = int(account_id)
    if _not_paused_until.get(key, 0.0) > time.monotonic():
        return True
    announced = False
    while await asyncio.to_thread(vacation_automations_paused, account_id):
        if stop_event is not None and stop_event.is_set():
            return False
        if not announced:
            logger.info("[%s] Automation is waiting for vacation mode to end", account_id)
            announced = True
        await asyncio.sleep(max(0.2, poll_interval))
    if announced:
        logger.info("[%s] Vacation ended; automation resumed", account_id)
    _not_paused_until[key] = time.monotonic() + _NOT_PAUSED_TTL_SEC
    return True


def enforce_vacation_lot_state(account_id: int, fp_account) -> int:
    account_id = int(account_id)
    with redis_lock(f"vacation:{account_id}", ttl=300, wait=0) as acquired:
        if not acquired:
            return 0

        with get_session_sync() as session:
            settings = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .first()
            )
            if not settings:
                return 0
            vacation_enabled = bool(settings.vacation_enabled)
            should_hide = bool(
                vacation_enabled and settings.vacation_deactivate_lots
            )
            pending_restore = (
                []
                if vacation_enabled
                else _saved_lot_ids(settings.vacation_saved_lots)
            )

        if should_hide:
            active_lot_ids = [
                int(lot["lot_id"])
                for lot in fp_account.get_lots()
                if lot.get("active") and lot.get("lot_id")
            ]
            for lot_id in active_lot_ids:
                fp_account.set_lot_active(lot_id, False)
            if active_lot_ids:
                logger.warning(
                    "[%s] Vacation guard deactivated %s active lots",
                    account_id,
                    len(active_lot_ids),
                )
            return len(active_lot_ids)

        if not pending_restore:
            return 0

        restored: list[int] = []
        failed: list[int] = []
        batch = pending_restore[:_VACATION_LOT_RESTORE_BATCH_SIZE]
        for lot_id in batch:
            try:
                fp_account.set_lot_active(lot_id, True)
            except Exception as error:
                failed.append(lot_id)
                logger.warning(
                    "[%s] Vacation restore postponed lot %s: %s",
                    account_id,
                    lot_id,
                    error,
                )
                if "429" in str(error) or "too many requests" in str(error).lower():
                    break
            else:
                restored.append(lot_id)

        attempted = set(restored + failed)
        untouched_batch = [lot_id for lot_id in batch if lot_id not in attempted]
        remaining = pending_restore[len(batch):] + failed + untouched_batch
        with get_session_sync() as session:
            settings = (
                session.query(AccountSettings)
                .filter_by(account_id=account_id)
                .with_for_update()
                .first()
            )
            if settings and not settings.vacation_enabled:
                current = _saved_lot_ids(settings.vacation_saved_lots)
                completed = set(restored)
                current_remaining = [
                    lot_id for lot_id in current if lot_id not in completed
                ]
                failed_set = set(failed)
                current_remaining = [
                    lot_id for lot_id in current_remaining
                    if lot_id not in failed_set
                ] + [lot_id for lot_id in remaining if lot_id in failed_set]
                settings.vacation_saved_lots = (
                    json.dumps(current_remaining) if current_remaining else None
                )
                session.commit()

        if restored:
            logger.info(
                "[%s] Vacation restore activated %s lots; %s remain",
                account_id,
                len(restored),
                max(0, len(pending_restore) - len(restored)),
            )
        return len(restored)
