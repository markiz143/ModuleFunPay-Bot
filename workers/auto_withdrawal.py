import asyncio
import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database.session import get_session_sync
from database.models import AccountSettings, WithdrawalLog
from workers.notification_formatter import funpay_profile_ref
from services.encryption_service import get_encryption_service
from services.async_runtime import sleep_or_stop
from services.redis_locks import redis_lock_async
from services.timezone_defaults import timezone_for_offset
from funpay_api.account import Account as FPAccount
from funpay_api.exceptions import RequestError
from funpay_api.account_async import AsyncAccount
from telegram.keyboards.ui import section_separator
from workers.notification_sender import send_notification

logger = logging.getLogger("workers.auto_withdrawal")

CHECK_INTERVAL = 300
BALANCE_REFRESH_TIMEOUT = 45
WITHDRAWAL_REQUEST_TIMEOUT = 60


def _build_withdrawal_account(fp_account) -> FPAccount:
    # Отдельная сессия: блокировка основной может не пускать вывод бесконечно.
    return FPAccount(
        golden_key=fp_account.golden_key,
        user_agent=fp_account.user_agent,
        requests_timeout=fp_account.requests_timeout,
        proxy=fp_account.proxy,
    )


async def auto_withdrawal_loop(manager, account_id: int, fp_account, user_id: int, stop_event: threading.Event):
    logger.info(f"[{account_id}] AutoWithdrawal запущен")
    withdrawal_account = _build_withdrawal_account(fp_account)
    aacc = AsyncAccount(withdrawal_account)

    try:
        while not stop_event.is_set():
            try:
                logger.info(f"[{account_id}] AutoWithdrawal проверяет баланс")
                # Две копии не должны вывести деньги дважды.
                async with redis_lock_async(f"worker:{account_id}:withdraw", ttl=300) as acquired:
                    if not acquired:
                        logger.debug(f"[{account_id}] withdraw: lock занят, skip")
                    else:
                        await _check_and_withdraw(
                            manager,
                            account_id,
                            withdrawal_account,
                            aacc,
                            user_id,
                        )
            except Exception as e:
                logger.error(f"[{account_id}] Ошибка в AutoWithdrawal: {e}", exc_info=True)
                _send_error_notification(
                    manager.bot,
                    user_id,
                    account_id,
                    fp_account.username,
                    "Не удалось проверить автовывод. Попробуйте снова позже.",
                )

            if await sleep_or_stop(stop_event, CHECK_INTERVAL):
                break
    finally:
        withdrawal_account._session.close()
        logger.info(f"[{account_id}] AutoWithdrawal остановлен")


async def _already_withdrawn_in_period(session, account_id: int, schedule: str) -> bool:
    now = datetime.utcnow()
    if schedule == "daily":
        cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif schedule == "weekly":
        cutoff = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    elif schedule == "monthly":
        cutoff = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        return False

    result = await session.execute(
        select(WithdrawalLog).where(
            WithdrawalLog.account_id == account_id,
            WithdrawalLog.status.in_(("pending", "completed", "unknown")),
            WithdrawalLog.created_at >= cutoff,
        )
    )
    return result.first() is not None


def _withdrawal_operation_key(
    account_id: int,
    schedule: str,
    method: str,
    balance: float,
    available: float,
    timezone_offset: float,
) -> str:
    try:
        offset = float(timezone_offset)
    except (TypeError, ValueError):
        offset = 3.0
    offset = max(-12.0, min(14.0, offset))
    local_now = datetime.now(timezone_for_offset(offset))

    if schedule == "daily":
        period = local_now.strftime("%Y-%m-%d")
    elif schedule == "weekly":
        iso_year, iso_week, _ = local_now.isocalendar()
        period = f"{iso_year}-W{iso_week:02d}"
    elif schedule == "monthly":
        period = local_now.strftime("%Y-%m")
    else:
        # Одинаковый баланс может появиться снова: ключ только по балансу пропустил бы новые деньги.
        attempt = local_now.strftime("%Y%m%dT%H%M%S%f")
        period = f"{attempt}:{balance:.2f}:{available:.2f}"

    return f"{account_id}:{schedule}:{period}:{method}"


def _load_withdrawal_config(account_id: int):
    with get_session_sync() as session:
        settings = (
            session.query(AccountSettings)
            .filter(AccountSettings.account_id == account_id)
            .one_or_none()
        )
        if not settings or not settings.auto_withdrawal_enabled:
            return None

        method = settings.withdrawal_method
        if not method:
            logger.warning(f"[{account_id}] Не выбран метод вывода")
            return None

        encryption = get_encryption_service()
        try:
            if method == "card":
                if not settings.withdrawal_card_encrypted:
                    logger.warning(f"[{account_id}] Не настроена карта для вывода")
                    return None
                address = encryption.decrypt(settings.withdrawal_card_encrypted)
                method_display = "Банковская карта"
            elif method == "sbp":
                if not settings.withdrawal_sbp_phone_encrypted or not settings.withdrawal_sbp_bank:
                    logger.warning(f"[{account_id}] Не настроены данные для вывода СБП")
                    return None
                address = encryption.decrypt(settings.withdrawal_sbp_phone_encrypted)
                method_display = f"СБП ({settings.withdrawal_sbp_bank})"
            elif method == "usdt":
                if not settings.withdrawal_usdt_address_encrypted:
                    logger.warning(f"[{account_id}] Не настроен USDT адрес для вывода")
                    return None
                address = encryption.decrypt(settings.withdrawal_usdt_address_encrypted)
                method_display = "USDT TRC20"
            else:
                logger.error(f"[{account_id}] Неизвестный метод вывода: {method}")
                return None
        except Exception as e:
            logger.error(f"[{account_id}] Не удалось расшифровать данные для вывода: {e}")
            return None

        bank_id = None
        if method == "sbp":
            from telegram.keyboards.settings_finances_kb import SBP_BANK_IDS
            bank_id = SBP_BANK_IDS.get(settings.withdrawal_sbp_bank)

        return {
            "method": method,
            "address": address,
            "method_display": method_display,
            "reserve": settings.withdrawal_reserve if settings.withdrawal_reserve is not None else 100,
            "min_amount": settings.withdrawal_min_amount if settings.withdrawal_min_amount is not None else 500,
            "schedule": settings.withdrawal_schedule or "on_amount",
            "timezone_offset": getattr(settings, "timezone_offset", 3.0),
            "bank_id": bank_id,
        }


async def _check_and_withdraw(manager, account_id: int, fp_account, aacc: AsyncAccount, user_id: int):
    config = _load_withdrawal_config(account_id)
    if config is None:
        return

    try:
        await asyncio.wait_for(aacc.get(), timeout=BALANCE_REFRESH_TIMEOUT)
        balance = fp_account.total_balance or 0
    except asyncio.TimeoutError:
        logger.error(
            f"[{account_id}] Таймаут обновления баланса для автовывода "
            f"({BALANCE_REFRESH_TIMEOUT}с)"
        )
        return
    except Exception as e:
        logger.error(f"[{account_id}] Не удалось получить баланс: {e}")
        return

    reserve = config["reserve"]
    min_amount = config["min_amount"]
    logger.info(
        f"[{account_id}] AutoWithdrawal: баланс={balance}, "
        f"порог={min_amount}, резерв={reserve}"
    )
    if balance < min_amount:
        return

    available = balance - reserve
    if available <= 0:
        return

    await _start_withdrawal_if_allowed(
        manager, account_id, fp_account, aacc, user_id,
        balance, available, reserve, config["schedule"], config["method"],
        config["address"], config["method_display"], config["timezone_offset"],
        config["bank_id"],
    )


async def _start_withdrawal_if_allowed(
    manager,
    account_id: int,
    fp_account,
    aacc: AsyncAccount,
    user_id: int,
    balance: float,
    available: float,
    reserve: float,
    schedule: str,
    method: str,
    address: str,
    method_display: str,
    timezone_offset: float,
    bank_id: str | None,
):
    reservation = _reserve_withdrawal_operation(
        account_id,
        schedule,
        method,
        balance,
        available,
        timezone_offset,
    )
    if reservation is None:
        return

    operation_key, withdrawal_log_id = reservation
    logger.info(
        f"[{account_id}] Начинаем вывод {available} руб. через {method_display} "
        f"(баланс={balance}, резерв={reserve})"
    )
    await _perform_reserved_withdrawal(
        manager.bot, account_id, fp_account, aacc, user_id,
        available, method, address, method_display, bank_id,
        operation_key, withdrawal_log_id,
    )


def _reserve_withdrawal_operation(
    account_id: int,
    schedule: str,
    method: str,
    balance: float,
    available: float,
    timezone_offset: float,
) -> tuple[str, int] | None:
    # Занимаем операцию до запроса к FunPay.
    operation_key = _withdrawal_operation_key(
        account_id, schedule, method, float(balance), float(available), timezone_offset
    )
    with get_session_sync() as session:
        unresolved = (
            session.query(WithdrawalLog.id)
            .filter(
                WithdrawalLog.account_id == account_id,
                WithdrawalLog.status.in_(("pending", "unknown")),
            )
            .first()
        )
        if unresolved is not None:
            logger.warning(
                "[%s] Новый вывод заблокирован до проверки предыдущей незавершённой операции",
                account_id,
            )
            return None

        existing_log = (
            session.query(WithdrawalLog)
            .filter(WithdrawalLog.operation_key == operation_key)
            .one_or_none()
        )
        if existing_log and existing_log.status in {"pending", "completed", "unknown"}:
            return None

        log = existing_log or WithdrawalLog(account_id=account_id)
        log.method = method
        log.amount = available
        log.status = "pending"
        log.operation_key = operation_key
        log.error_message = None
        log.completed_at = None
        if existing_log is None:
            log.created_at = datetime.utcnow()
        session.add(log)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        return operation_key, log.id


def _finish_withdrawal_operation(
    withdrawal_log_id: int,
    status: str,
    *,
    withdrawal_id: str | None = None,
    commission: float | None = None,
    error_message: str | None = None,
) -> None:
    with get_session_sync() as session:
        log = session.get(WithdrawalLog, withdrawal_log_id)
        if log is None:
            raise RuntimeError(f"Withdrawal log {withdrawal_log_id} not found")
        log.status = status
        log.withdrawal_id = withdrawal_id
        if commission is not None:
            log.commission = commission
        log.error_message = error_message
        log.completed_at = datetime.utcnow()
        session.commit()


async def _perform_reserved_withdrawal(
    bot, account_id: int, fp_account, aacc: AsyncAccount, user_id: int,
    amount: float, method: str, address: str, method_display: str,
    bank_id: str | None, operation_key: str, withdrawal_log_id: int,
):
    try:
        result = await asyncio.wait_for(
            aacc.withdraw(method=method, amount=amount, address=address, bank_id=bank_id),
            timeout=WITHDRAWAL_REQUEST_TIMEOUT,
        )
        amount_to_receive = result.get("amount", amount)
        commission = amount * 0.06 if method == "usdt" else amount - amount_to_receive
        withdrawal_id = result.get("withdrawal_id")
        if withdrawal_id in (None, "", "unknown"):
            withdrawal_id = f"local-{withdrawal_log_id}"
        _finish_withdrawal_operation(
            withdrawal_log_id,
            "completed",
            withdrawal_id=str(withdrawal_id),
            commission=commission,
        )
        _send_success_notification(
            bot, user_id, account_id, fp_account.username,
            amount, amount_to_receive, commission, method_display, method,
        )
        logger.info(
            f"[{account_id}] Вывод {amount} руб. успешно выполнен "
            f"(ID: {withdrawal_id})"
        )
    except RequestError as e:
        _finish_withdrawal_operation(
            withdrawal_log_id,
            "failed",
            error_message="Не удалось выполнить вывод.",
        )
        _send_error_notification(
            bot, user_id, account_id, fp_account.username,
            "Не удалось выполнить вывод. Проверьте реквизиты и попробуйте позже.",
        )
        logger.error(f"[{account_id}] Ошибка вывода: {e}")
    except Exception as e:
        _finish_withdrawal_operation(
            withdrawal_log_id,
            "unknown",
            error_message="Не удалось подтвердить результат вывода.",
        )
        _send_error_notification(
            bot, user_id, account_id, fp_account.username,
            "Результат операции не удалось подтвердить. Новый вывод не будет выполнен до ручной проверки.",
        )
        logger.error(
            "[%s] Результат вывода %s неизвестен: %s",
            account_id, operation_key, e, exc_info=True,
        )


async def _perform_withdrawal(
    session, bot, account_id: int, fp_account, aacc: AsyncAccount, user_id: int,
    amount: float, method: str, address: str, method_display: str,
    operation_key: str, existing_log: WithdrawalLog | None = None,
):
    withdrawal_log = existing_log or WithdrawalLog(account_id=account_id)
    withdrawal_log.method = method
    withdrawal_log.amount = amount
    withdrawal_log.status = "pending"
    withdrawal_log.operation_key = operation_key
    withdrawal_log.error_message = None
    withdrawal_log.completed_at = None
    if existing_log is None:
        withdrawal_log.created_at = datetime.utcnow()
    session.add(withdrawal_log)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        logger.info(
            "[%s] Параллельная операция вывода %s остановлена",
            account_id,
            operation_key,
        )
        return

    try:
        bank_id = None
        if method == "sbp":
            from telegram.keyboards.settings_finances_kb import SBP_BANK_IDS
            settings_result = await session.execute(
                select(AccountSettings).where(AccountSettings.account_id == account_id)
            )
            settings = settings_result.scalar_one_or_none()
            if settings and settings.withdrawal_sbp_bank:
                bank_id = SBP_BANK_IDS.get(settings.withdrawal_sbp_bank)
                if not bank_id:
                    logger.warning(f"[{account_id}] Не найден ID для банка: {settings.withdrawal_sbp_bank}")

        result = await asyncio.wait_for(
            aacc.withdraw(
                method=method,
                amount=amount,
                address=address,
                bank_id=bank_id,
            ),
            timeout=WITHDRAWAL_REQUEST_TIMEOUT,
        )

        amount_to_receive = result.get("amount", amount)

        if method == "usdt":
            commission = amount * 0.06
        else:
            commission = amount - amount_to_receive

        withdrawal_log.status = "completed"
        withdrawal_log.withdrawal_id = result.get("withdrawal_id")
        withdrawal_log.commission = commission
        withdrawal_log.completed_at = datetime.utcnow()
        await session.commit()

        _send_success_notification(
            bot, user_id, account_id, fp_account.username,
            amount, amount_to_receive, commission, method_display, method,
        )

        logger.info(
            f"[{account_id}] Вывод {amount} руб. успешно выполнен "
            f"(ID: {result.get('withdrawal_id')})"
        )

    except RequestError as e:
        withdrawal_log.status = "failed"
        withdrawal_log.error_message = "Не удалось выполнить вывод."
        withdrawal_log.completed_at = datetime.utcnow()
        await session.commit()

        _send_error_notification(
            bot, user_id, account_id, fp_account.username,
            "Не удалось выполнить вывод. Проверьте реквизиты "
            "и попробуйте позже.",
        )
        logger.error(f"[{account_id}] Ошибка вывода: {e}")
    except Exception as e:
        withdrawal_log.status = "unknown"
        withdrawal_log.error_message = (
            "Не удалось подтвердить результат вывода."
        )
        withdrawal_log.completed_at = datetime.utcnow()
        await session.commit()
        _send_error_notification(
            bot,
            user_id,
            account_id,
            fp_account.username,
            "Результат операции не удалось подтвердить. "
            "Новый вывод не будет выполнен до ручной проверки.",
        )
        logger.error(
            "[%s] Результат вывода %s неизвестен: %s",
            account_id,
            operation_key,
            e,
            exc_info=True,
        )


def _send_success_notification(
    bot,
    user_id: int,
    account_id: int,
    username: str,
    amount: float,
    amount_to_receive: float,
    commission: float,
    method_display: str,
    method: str = "",
):
    if method == "usdt":
        receive_line = f"💎 К получению: <code>~{amount_to_receive:.2f} USDT</code>\n"
    else:
        receive_line = f"💵 К получению: <code>{amount_to_receive:.0f} ₽</code>\n"
    text_detailed = (
        f"✅ <b>Автовывод выполнен!</b>\n\n"
        f"💰 Сумма вывода: <code>{amount:.0f} ₽</code>\n"
        f"{receive_line}"
        f"💸 Комиссия: <code>{commission:.0f} ₽</code>\n"
        f"💳 Способ: <code>{method_display}</code>\n"
        f'📱 Аккаунт: <a href="https://funpay.com/users/{funpay_profile_ref(username)}">{username}</a>'
    )
    text_brief = (
        f"✅ Автовывод выполнен! • "
        f"<code>{amount:.0f} ₽ → {amount_to_receive:.0f} ₽ ({method_display})</code>"
    )
    send_notification(bot, user_id, account_id, "auto_withdrawal",
                      text_detailed, text_brief, None, None)


def _send_error_notification(bot, user_id: int, account_id: int, username: str, error: str):
    text_detailed = (
        f"❌ <b>Ошибка автовывода!</b>\n\n"
        f'📱 Аккаунт: <a href="https://funpay.com/users/{funpay_profile_ref(username)}">{username}</a>\n'
        f"⚠️ Ошибка: <code>{error}</code>\n\n"
        f"{section_separator('Ошибка вывода')}\n\n"
        f"Проверьте настройки вывода в разделе <b>Финансы</b>."
    )
    text_brief = (
        f'❌ Ошибка автовывода! • '
        f'<a href="https://funpay.com/users/{funpay_profile_ref(username)}">{username}</a>'
    )
    send_notification(bot, user_id, account_id, "auto_withdrawal",
                      text_detailed, text_brief, None, None)
