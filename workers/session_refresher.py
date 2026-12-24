import asyncio
import logging
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import select, text

from database.models import AccountStatus, FunPayAccount, WorkerState
from database.session import get_session
from services.account_service import AccountService
from services.async_runtime import runtime, sleep_or_stop
from funpay_api.account_async import AsyncAccount
from workers.notification_sender import deliver_notification_confirmed, send_notification
from workers.notification_formatter import (
    format_account_restored_notification,
    format_balance_notification,
    format_proxy_restored_notification,
)
from workers.event_handlers import _now_msk

logger = logging.getLogger("workers.session")

REFRESH_INTERVAL = 3600
ERROR_CHECK_INTERVAL = 300
SESSION_REFRESH_ATTEMPTS = 3
_balance_notification_lock = threading.Lock()


async def _refresh_account_session(aacc: AsyncAccount) -> None:
    last_error: Exception | None = None
    for attempt in range(1, SESSION_REFRESH_ATTEMPTS + 1):
        try:
            await aacc.get(update_phpsessid=True)
            return
        except Exception as error:
            last_error = error
            if attempt < SESSION_REFRESH_ATTEMPTS:
                await asyncio.sleep(attempt * 2)
    assert last_error is not None
    raise last_error


def _downtime_minutes(down_since: datetime | None) -> int:
    if down_since is None:
        return 0
    if down_since.tzinfo is None:
        down_since = down_since.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - down_since).total_seconds() // 60))


async def _send_restored_notification(
    bot,
    user_id: int,
    account_id: int,
    account_name: str,
    *,
    proxy_was_down: bool,
    proxy_down_since: datetime | None,
) -> None:
    from services.timezone_defaults import account_now

    now = account_now(account_id)
    formatter = (
        format_proxy_restored_notification
        if proxy_was_down
        else format_account_restored_notification
    )
    event_type = "proxy_restored" if proxy_was_down else "account_restored"
    downtime_minutes = _downtime_minutes(proxy_down_since) if proxy_was_down else 0

    text_detailed, kb_detailed = formatter(
        account_name=account_name,
        downtime_minutes=downtime_minutes,
        date_str=now.strftime("%d.%m.%Y"),
        time_str=now.strftime("%H:%M"),
        is_brief=False,
    )
    text_brief, kb_brief = formatter(
        account_name=account_name,
        downtime_minutes=downtime_minutes,
        date_str=now.strftime("%d.%m.%Y"),
        time_str=now.strftime("%H:%M"),
        is_brief=True,
    )
    await send_notification(
        bot,
        user_id,
        account_id,
        event_type,
        text_detailed,
        text_brief,
        kb_detailed,
        kb_brief,
    )


async def session_refresh_loop(manager, stop_event: threading.Event):
    logger.info("SessionRefresher запущен")

    last_full_refresh = 0

    try:
        while not stop_event.is_set():
            if await sleep_or_stop(stop_event, ERROR_CHECK_INTERVAL):
                break

            now_ts = time.time()

            await _check_error_accounts(manager, stop_event)

            if now_ts - last_full_refresh < REFRESH_INTERVAL:
                continue

            last_full_refresh = now_ts

            recovered_accounts = []

            for account_id, worker in list(manager._account_workers.items()):
                if stop_event.is_set():
                    break

                fp_account = worker.get("fp_account")
                user_id = worker.get("user_id")
                if not fp_account:
                    continue

                aacc = AsyncAccount(fp_account)

                try:
                    await _refresh_account_session(aacc)
                    logger.debug(
                        f"[{account_id}] Сессия обновлена: "
                        f"баланс {fp_account.total_balance}₽"
                    )

                    import asyncio as _asyncio
                    await _asyncio.to_thread(
                        _check_balance_notification,
                        manager.bot, account_id, user_id,
                        fp_account.total_balance, fp_account.username,
                    )

                    async with get_session() as session:
                        result = await session.execute(
                            select(FunPayAccount).where(FunPayAccount.id == account_id)
                        )
                        acc = result.scalar_one_or_none()
                        if acc and acc.status == AccountStatus.ERROR:
                            state_result = await session.execute(
                                select(WorkerState).where(WorkerState.account_id == account_id)
                            )
                            worker_state = state_result.scalar_one_or_none()
                            proxy_was_down = bool(worker_state and worker_state.proxy_was_down)
                            proxy_down_since = (
                                worker_state.proxy_down_since if worker_state else None
                            )

                            recovered_accounts.append((
                                account_id,
                                user_id,
                                fp_account.username,
                                proxy_was_down,
                                proxy_down_since,
                            ))

                except Exception as e:
                    logger.warning(
                        "[%s] Не удалось обновить сессию после %s попыток: %s. "
                        "Статус аккаунта не меняется; основной опрос продолжает работу.",
                        account_id,
                        SESSION_REFRESH_ATTEMPTS,
                        e,
                    )
                    continue

            for (
                acc_id,
                user_id,
                username,
                proxy_was_down,
                proxy_down_since,
            ) in recovered_accounts:
                try:
                    started = await _ensure_account_workers(manager, acc_id)
                except Exception as e:
                    logger.error(f"[{acc_id}] Ошибка перезапуска воркеров: {e}")
                    started = False

                if not started:
                    await _mark_recovery_pending(acc_id)
                    continue

                await _confirm_account_recovery(acc_id)
                await _send_restored_notification(
                    manager.bot,
                    user_id,
                    acc_id,
                    username,
                    proxy_was_down=proxy_was_down,
                    proxy_down_since=proxy_down_since,
                )
    finally:
        logger.info("SessionRefresher остановлен")


async def _check_error_accounts(manager, stop_event: threading.Event):
    from bot.config import Config

    total_shards = Config.TOTAL_SHARDS
    shard_id = Config.SHARD_ID
    if not isinstance(total_shards, int) or isinstance(total_shards, bool):
        total_shards = 1
    if not isinstance(shard_id, int) or isinstance(shard_id, bool):
        shard_id = 0

    async with get_session() as session:
        query = select(FunPayAccount).where(
            FunPayAccount.status == AccountStatus.ERROR,
        )
        if total_shards > 1:
            query = query.where(
                FunPayAccount.id % total_shards == shard_id
            )
        result = await session.execute(query)
        error_accounts = list(result.scalars().all())

        if not error_accounts:
            return

        logger.info(f"Найдено {len(error_accounts)} ERROR аккаунтов для проверки")

        for acc in error_accounts:
            if stop_event.is_set():
                break

            try:
                check_result = await AccountService.check_account(
                    acc.id, acc.user_id, activate_on_success=False
                )
                if not check_result.get("success"):
                    continue

                state_result = await session.execute(
                    select(WorkerState).where(WorkerState.account_id == acc.id)
                )
                worker_state = state_result.scalar_one_or_none()
                proxy_was_down = bool(worker_state and worker_state.proxy_was_down)
                proxy_down_since = worker_state.proxy_down_since if worker_state else None

                try:
                    started = await _ensure_account_workers(manager, acc.id)
                except Exception as e:
                    logger.error(f"[{acc.id}] Ошибка перезапуска воркеров: {e}")
                    started = False

                if not started:
                    await _mark_recovery_pending(acc.id)
                    continue

                await _confirm_account_recovery(acc.id)
                logger.info(f"[{acc.id}] Соединение аккаунта {acc.username} восстановлено")

                await _send_restored_notification(
                    manager.bot,
                    acc.user_id,
                    acc.id,
                    acc.username,
                    proxy_was_down=proxy_was_down,
                    proxy_down_since=proxy_down_since,
                )

            except Exception as e:
                logger.debug(f"[{acc.id}] Аккаунт {acc.username} всё ещё недоступен: {e}")
                continue


async def _ensure_account_workers(manager, account_id: int) -> bool:
    running_check = getattr(manager, "account_workers_running", None)
    if callable(running_check) and running_check(account_id):
        return True

    import asyncio as _asyncio

    return bool(await _asyncio.to_thread(manager.restart_account, account_id))


async def _mark_recovery_pending(account_id: int) -> None:
    async with get_session() as session:
        account = await session.get(FunPayAccount, account_id)
        if account:
            if account.status != AccountStatus.ERROR or not account.status_message:
                account.status_message = (
                    "Соединение с FunPay восстановлено, но автоматика ещё запускается"
                )
            account.status = AccountStatus.ERROR
            await session.commit()
    logger.error(
        "[%s] Аккаунт оставлен в ERROR: критические воркеры не запущены",
        account_id,
    )


async def _clear_proxy_outage(account_id: int) -> None:
    async with get_session() as session:
        result = await session.execute(
            select(WorkerState).where(WorkerState.account_id == account_id)
        )
        worker_state = result.scalar_one_or_none()
        if worker_state and worker_state.proxy_was_down:
            worker_state.proxy_was_down = False
            worker_state.proxy_down_since = None
            await session.commit()


async def _confirm_account_recovery(account_id: int) -> None:
    async with get_session() as session:
        account = await session.get(FunPayAccount, account_id)
        if account:
            account.status = AccountStatus.ACTIVE
            account.status_message = None
        result = await session.execute(
            select(WorkerState).where(WorkerState.account_id == account_id)
        )
        state = result.scalar_one_or_none()
        if state:
            state.proxy_was_down = False
            state.proxy_down_since = None
        await session.commit()


def _check_balance_notification(bot, account_id: int, user_id: int, balance: float, fp_username: str):
    from database.models import AccountSettings, WorkerState
    from database.session import get_session_sync
    with _balance_notification_lock, get_session_sync() as session:
        if session.bind.dialect.name == "postgresql":
            session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": 2_140_800_000 + int(account_id)},
            )
        settings = session.query(AccountSettings).filter_by(account_id=account_id).first()
        if not settings or not settings.balance_notification_enabled:
            return

        state = (
            session.query(WorkerState)
            .filter_by(account_id=account_id)
            .with_for_update()
            .first()
        )
        if balance < settings.balance_threshold:
            if state and state.last_balance_notification is not None:
                state.last_balance_notification = None
                session.commit()
            return

        if state and state.last_balance_notification:
            return

        text_d, kb_d = format_balance_notification(fp_username, balance, settings.balance_threshold, False)
        text_b, kb_b = format_balance_notification(fp_username, balance, settings.balance_threshold, True)

        try:
            delivered = bool(
                runtime.submit(
                    deliver_notification_confirmed(
                        bot,
                        user_id,
                        account_id,
                        "balance_notification",
                        text_d,
                        text_b,
                        kb_d,
                        kb_b,
                        suppressed_is_success=False,
                    )
                ).result(timeout=45)
            )
        except Exception:
            logger.exception(
                "[%s] Не удалось подтвердить доставку уведомления о балансе",
                account_id,
            )
            delivered = False
        if not delivered:
            return

        if state:
            state.last_balance_notification = _now_msk()
        else:
            state = WorkerState(
                account_id=account_id,
                last_balance_notification=_now_msk(),
            )
            session.add(state)
        session.commit()
