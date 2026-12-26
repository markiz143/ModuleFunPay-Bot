from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from sqlalchemy import Table, delete, update

from database.models import AutoDeliveryLotConfig, AutoDeliveryProduct, Base
from database.session import get_session_sync
from funpay_api.exceptions import AuthenticationError
from plugin_platform import registry

logger = logging.getLogger("services.lots_bulk")

ACTIONS = ("off", "on", "del")
LOT_PAUSE = 0.5
RATE_LIMIT_WAITS = (10.0, 30.0)

_BINDING_TABLES = {
    table: column for plugin in registry.plugins() for table, column in plugin.spec.lot_tables.items()
}
_DISABLE_TABLES = {
    table: columns for plugin in registry.plugins() for table, columns in plugin.spec.lot_switch_tables.items()
}

_running: dict[int, threading.Event] = {}
_running_lock = threading.Lock()


@dataclass
class BulkResult:
    action: str
    total: int = 0
    done: int = 0
    changed: int = 0
    failed: int = 0
    kept_off: int = 0
    paused_left: int = 0
    logged_out: bool = False
    cancelled: bool = False
    changed_ids: list[int] = field(default_factory=list)


def claim(account_id: int) -> threading.Event | None:
    with _running_lock:
        if account_id in _running:
            return None
        event = threading.Event()
        _running[account_id] = event
        return event


def release(account_id: int) -> None:
    with _running_lock:
        _running.pop(account_id, None)


def request_stop(account_id: int) -> bool:
    with _running_lock:
        event = _running.get(account_id)
    if event is None:
        return False
    event.set()
    return True


def is_running(account_id: int) -> bool:
    with _running_lock:
        return account_id in _running


def _table(name: str) -> Table | None:
    return Base.metadata.tables.get(name)


def _lot_id(lot: dict) -> int | None:
    try:
        value = int(lot.get("lot_id") or 0)
    except (TypeError, ValueError):
        return None
    return value or None


def stock_hidden_lot_ids(account_id: int) -> set[int]:
    with get_session_sync() as session:
        return registry.hidden_lots(session, account_id)


def plan(lots: list[dict], action: str, account_id: int) -> tuple[list[dict], int]:
    with_ids = [lot for lot in lots if _lot_id(lot)]
    if action == "off":
        return [lot for lot in with_ids if lot.get("active", True)], 0
    if action == "on":
        inactive = [lot for lot in with_ids if not lot.get("active", True)]
        hidden = stock_hidden_lot_ids(account_id) if inactive else set()
        targets = [lot for lot in inactive if _lot_id(lot) not in hidden]
        return targets, len(inactive) - len(targets)
    if action == "del":
        return with_ids, 0
    raise ValueError(f"unknown action {action!r}")


def _is_wait_error(error: Exception) -> bool:
    text = str(error).casefold()
    return any(marker in text for marker in ("подожд", "много предложений", "too many", "429"))


def _is_logged_out(error: Exception) -> bool:
    text = str(error).casefold()
    return isinstance(error, AuthenticationError) or "golden_key" in text or "авториз" in text


def _set_active(fp, lot: dict, active: bool, sleep: Callable[[float], None]) -> None:
    lot_id = _lot_id(lot)
    node_id = lot.get("node_id") or None
    for wait in (*RATE_LIMIT_WAITS, None):
        try:
            result = fp.set_lot_active(lot_id, active, node_id=node_id)
            if result is False:
                raise RuntimeError("FunPay не подтвердил изменение лота")
            return
        except Exception as error:
            if wait is None or "429" not in str(error):
                raise
            logger.info("Лот %s: FunPay ответил 429, повтор через %s с", lot_id, wait)
            sleep(wait)


def run(
    fp,
    account_id: int,
    lots: list[dict],
    action: str,
    cancel_event: threading.Event,
    progress: Callable[[BulkResult], None] | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> BulkResult:
    targets, kept_off = plan(lots, action, account_id)
    result = BulkResult(action=action, total=len(targets), kept_off=kept_off)
    changed_lots: list[dict] = []
    for index, lot in enumerate(targets):
        if cancel_event.is_set():
            result.cancelled = True
            break
        if index:
            sleep(LOT_PAUSE)
        lot_id = int(lot["lot_id"])
        try:
            if action == "del":
                if not fp.delete_lot(lot_id):
                    raise RuntimeError("FunPay не подтвердил удаление лота")
            else:
                _set_active(fp, lot, action == "on", sleep)
            result.changed += 1
            result.changed_ids.append(int(lot_id))
            changed_lots.append(lot)
        except Exception as error:
            if _is_logged_out(error):
                result.logged_out = True
                result.paused_left = len(targets) - index
                break
            if _is_wait_error(error):
                result.paused_left = len(targets) - index
                break
            result.failed += 1
            logger.warning(
                "[%s] bulk %s lot %s failed: %s", account_id, action, lot_id, type(error).__name__,
            )
        result.done = index + 1
        if progress is not None:
            progress(result)

    if result.changed_ids:
        try:
            if action == "del":
                cleanup_deleted_lots(account_id, result.changed_ids)
            else:
                mark_plugin_visibility(account_id, result.changed_ids, hide=action == "off")
        except Exception:
            logger.exception("[%s] bulk %s: plugin state update failed", account_id, action)
        _remember(account_id, changed_lots, action)
    logger.info(
        "[%s] bulk %s: total=%s changed=%s failed=%s kept_off=%s paused_left=%s cancelled=%s",
        account_id, action, result.total, result.changed, result.failed, result.kept_off,
        result.paused_left, result.cancelled,
    )
    return result


def _remember(account_id: int, lots: list[dict], action: str) -> None:
    from services import lots_inventory

    for lot in lots:
        try:
            if action == "del":
                lots_inventory.forget_lot(account_id, int(lot["lot_id"]))
            else:
                lots_inventory.set_lot_active(account_id, lot, action == "on")
        except Exception as error:
            logger.debug("lots inventory update skipped: %s", type(error).__name__)


def mark_plugin_visibility(account_id: int, lot_ids: list[int], *, hide: bool) -> None:
    # Проверка наличия не должна снова включить лот, выключенный вручную.
    with get_session_sync() as session:
        registry.lots_switched(session, account_id, [int(value) for value in lot_ids], hide)
        session.commit()


def cleanup_deleted_lots(account_id: int, lot_ids: list[int]) -> None:
    ids = [int(value) for value in lot_ids]
    text_ids = [str(value) for value in ids]
    with get_session_sync() as session:
        for name, column in _BINDING_TABLES.items():
            table = _table(name)
            if table is None:
                continue
            values = text_ids if table.c[column].type.python_type is str else ids
            session.execute(
                delete(table).where(table.c.account_id == account_id, table.c[column].in_(values))
            )
        for name, (column, flag) in _DISABLE_TABLES.items():
            table = _table(name)
            if table is None:
                continue
            values = text_ids if table.c[column].type.python_type is str else ids
            session.execute(
                update(table)
                .where(table.c.account_id == account_id, table.c[column].in_(values))
                .values({flag: False})
            )
        session.execute(delete(AutoDeliveryProduct).where(
            AutoDeliveryProduct.account_id == account_id,
            AutoDeliveryProduct.lot_id.in_(ids),
            AutoDeliveryProduct.is_delivered == False,  # noqa: E712
        ))
        session.execute(delete(AutoDeliveryLotConfig).where(
            AutoDeliveryLotConfig.account_id == account_id, AutoDeliveryLotConfig.lot_id.in_(ids),
        ))
        session.commit()
