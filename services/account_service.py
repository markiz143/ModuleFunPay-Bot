import asyncio
from datetime import datetime, timezone
import logging
from typing import Optional
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (
    AccountSettings,
    AccountStatus,
    FunPayAccount,
    User,
)
from database.session import get_session
from services.encryption_service import get_encryption_service
from services.timezone_defaults import (
    timezone_name_for_language,
    timezone_offset_for_language,
)
from funpay_api.account import parse_proxy, try_connect_with_proxy

logger = logging.getLogger("services.account")
_account_check_tasks: dict[tuple[int, int, bool], asyncio.Task] = {}


class ProxyInUseError(ValueError):
    # Имя чужого аккаунта не показываем.

    def __init__(self, username: str | None = None):
        super().__init__("Этот прокси уже используется другим аккаунтом")
        self.username = username


def proxy_identity(proxy_string: str | None) -> tuple[str, int | None, str] | None:
    try:
        proxy = parse_proxy(proxy_string or "")
        if not proxy:
            return None
        url = urlsplit(proxy.get("https") or proxy.get("http") or "")
        host = (url.hostname or "").lower()
        port = url.port
    except ValueError:
        return None
    if not host:
        return None
    return host, port, unquote(url.username or "")


class AccountService:
    @staticmethod
    async def get_or_create_user(
        telegram_id: int,
        username: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
    ) -> User:
        async with get_session() as session:
            result = await session.execute(
                select(User).where(User.id == telegram_id)
            )
            user = result.scalar_one_or_none()

            if not user:
                user = User(
                    id=telegram_id,
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                )
                session.add(user)
                await session.flush()
                logger.info(f"Создан новый пользователь: {telegram_id}")
            else:
                if username and user.username != username:
                    user.username = username
                if first_name and user.first_name != first_name:
                    user.first_name = first_name
                if last_name and user.last_name != last_name:
                    user.last_name = last_name

            return user

    @staticmethod
    async def get_user_accounts(telegram_id: int) -> list[FunPayAccount]:
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.user_id == telegram_id)
                .order_by(FunPayAccount.created_at)
            )
            return list(result.scalars().all())

    @staticmethod
    async def get_account_by_id(account_id: int, telegram_id: int) -> Optional[FunPayAccount]:
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    def validate_golden_key(
        golden_key: str,
        proxy_string: Optional[str] = None,
        *,
        timeout: int = 20,
        attempts: int = 3,
        ip_timeout: int = 10,
    ) -> dict:
        if not proxy_string or not proxy_string.strip():
            return {
                "success": False,
                "error": "Прокси обязателен для подключения аккаунта",
            }

        return try_connect_with_proxy(
            golden_key,
            proxy_string,
            timeout=timeout,
            attempts=attempts,
            ip_timeout=ip_timeout,
        )

    @staticmethod
    async def _find_proxy_owner(
        session: AsyncSession,
        proxy_string: str | None,
        *,
        exclude_account_id: int | None = None,
    ) -> FunPayAccount | None:
        wanted = proxy_identity(proxy_string)
        if wanted is None:
            return None
        encryption = get_encryption_service()
        query = select(FunPayAccount).where(FunPayAccount.proxy_encrypted.is_not(None))
        if exclude_account_id is not None:
            query = query.where(FunPayAccount.id != exclude_account_id)
        for account in (await session.execute(query)).scalars():
            try:
                existing = proxy_identity(encryption.decrypt(account.proxy_encrypted or ""))
            except Exception:
                logger.debug("Прокси аккаунта %s не прочитан при проверке дублей", account.id)
                continue
            if existing == wanted:
                return account
        return None

    @staticmethod
    async def ensure_proxy_is_free(
        proxy_string: str | None,
        telegram_id: int,
        *,
        exclude_account_id: int | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        if session is None:
            async with get_session() as own_session:
                return await AccountService.ensure_proxy_is_free(
                    proxy_string,
                    telegram_id,
                    exclude_account_id=exclude_account_id,
                    session=own_session,
                )
        owner = await AccountService._find_proxy_owner(
            session, proxy_string, exclude_account_id=exclude_account_id,
        )
        if owner is not None:
            logger.info(
                "Отклонён прокси: уже используется аккаунтом %s (тот же пользователь: %s)",
                owner.id, owner.user_id == telegram_id,
            )
            raise ProxyInUseError(owner.username if owner.user_id == telegram_id else None)

    @staticmethod
    async def add_account(
        telegram_id: int,
        golden_key: str,
        username: str,
        funpay_user_id: Optional[int] = None,
        proxy_string: Optional[str] = None,
    ) -> FunPayAccount:
        if not proxy_string or not proxy_string.strip():
            raise ValueError("Прокси обязателен для подключения аккаунта")

        encryption = get_encryption_service()
        secret_reference: str | None = None

        try:
            async with get_session() as session:
                if funpay_user_id:
                    other_user = await session.execute(
                        select(FunPayAccount)
                        .where(FunPayAccount.funpay_user_id == funpay_user_id)
                        .where(FunPayAccount.user_id != telegram_id)
                    )
                    if other_user.scalar_one_or_none():
                        raise ValueError(
                            f"Аккаунт {username} уже привязан к другому пользователю Telegram. "
                            f"Если вы потеряли доступ к прежнему аккаунту — обратитесь в поддержку."
                        )

                existing = await session.execute(
                    select(FunPayAccount)
                    .where(FunPayAccount.user_id == telegram_id)
                    .where(FunPayAccount.username == username)
                )
                if existing.scalar_one_or_none():
                    raise ValueError(f"Аккаунт {username} уже подключён")

                await AccountService.ensure_proxy_is_free(
                    proxy_string, telegram_id, session=session,
                )

                # В базе только ссылка, сам ключ в secret_store.
                secret_reference = encryption.store_secret(golden_key)
                account = FunPayAccount(
                    user_id=telegram_id,
                    username=username,
                    funpay_user_id=funpay_user_id,
                    golden_key_encrypted=secret_reference,
                    proxy_encrypted=encryption.encrypt(proxy_string),
                    status=AccountStatus.ACTIVE,
                    last_checked_at=datetime.now(timezone.utc),
                )
                session.add(account)
                await session.flush()

                owner = await session.get(User, telegram_id)
                settings = AccountSettings(
                    account_id=account.id,
                    timezone_offset=timezone_offset_for_language(
                        getattr(owner, "language", "ru")
                    ),
                    timezone_name=timezone_name_for_language(
                        getattr(owner, "language", "ru")
                    ),
                )
                session.add(settings)
                await session.flush()

                logger.info(f"Добавлен аккаунт {username} для пользователя {telegram_id}")
                return account
        except Exception:
            if secret_reference:
                encryption.delete_secret(secret_reference)
            raise

    @staticmethod
    async def update_golden_key(
        account_id: int,
        telegram_id: int,
        new_golden_key: str,
        verified_funpay_user_id: int | None = None,
        verified_username: str | None = None,
    ) -> Optional[FunPayAccount]:
        encryption = get_encryption_service()

        new_reference: str | None = None
        old_reference: str | None = None
        updated_account: FunPayAccount | None = None

        try:
            async with get_session() as session:
                result = await session.execute(
                    select(FunPayAccount)
                    .where(FunPayAccount.id == account_id)
                    .where(FunPayAccount.user_id == telegram_id)
                )
                account = result.scalar_one_or_none()

                if not account:
                    return None

                if verified_funpay_user_id is None:
                    raise ValueError("Не удалось определить владельца нового Golden Key.")
                if (
                    account.funpay_user_id is not None
                    and int(account.funpay_user_id) != int(verified_funpay_user_id)
                ):
                    raise ValueError(
                        "Этот Golden Key принадлежит другому FunPay-аккаунту."
                    )

                duplicate = await session.execute(
                    select(FunPayAccount.id)
                    .where(FunPayAccount.funpay_user_id == int(verified_funpay_user_id))
                    .where(FunPayAccount.id != account_id)
                )
                if duplicate.scalar_one_or_none() is not None:
                    raise ValueError("Этот FunPay-аккаунт уже подключён к боту.")

                old_reference = account.golden_key_encrypted
                new_reference = encryption.store_secret(new_golden_key)
                account.golden_key_encrypted = new_reference
                account.funpay_user_id = int(verified_funpay_user_id)
                if verified_username:
                    account.username = verified_username
                account.status = AccountStatus.ACTIVE
                account.status_message = None
                account.last_checked_at = datetime.now(timezone.utc)
                updated_account = account

                logger.info(f"Обновлён ключ аккаунта {account.username}")
        except Exception:
            if new_reference:
                encryption.delete_secret(new_reference)
            raise

        try:
            encryption.delete_secret(old_reference)
        except Exception:
            logger.warning(
                "Не удалось удалить прежний секрет аккаунта %s после обновления",
                account_id,
            )
        return updated_account

    @staticmethod
    async def update_proxy(
        account_id: int,
        telegram_id: int,
        proxy_string: Optional[str],
    ) -> Optional[FunPayAccount]:
        if not proxy_string or not proxy_string.strip():
            raise ValueError("Прокси обязателен для аккаунта")

        encryption = get_encryption_service()

        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            account = result.scalar_one_or_none()

            if not account:
                return None

            try:
                current = (
                    proxy_identity(encryption.decrypt(account.proxy_encrypted))
                    if account.proxy_encrypted
                    else None
                )
            except Exception:
                current = None
            if current is None or current != proxy_identity(proxy_string):
                await AccountService.ensure_proxy_is_free(
                    proxy_string, telegram_id, exclude_account_id=account_id, session=session,
                )
            account.proxy_encrypted = encryption.encrypt(proxy_string) if proxy_string else None
            account.last_checked_at = datetime.now(timezone.utc)

            logger.info(f"Обновлён прокси аккаунта {account.username}")
            return account

    @staticmethod
    async def check_account(
        account_id: int, telegram_id: int, *, activate_on_success: bool = True
    ) -> dict:
        key = (account_id, telegram_id, activate_on_success)
        task = _account_check_tasks.get(key)
        if task is None or task.done():
            task = asyncio.create_task(
                AccountService._check_account_once(
                    account_id, telegram_id, activate_on_success=activate_on_success
                )
            )
            _account_check_tasks[key] = task

            def cleanup(completed_task: asyncio.Task) -> None:
                if _account_check_tasks.get(key) is completed_task:
                    _account_check_tasks.pop(key, None)

            task.add_done_callback(cleanup)

        return await asyncio.shield(task)

    @staticmethod
    async def _check_account_once(
        account_id: int, telegram_id: int, *, activate_on_success: bool = True
    ) -> dict:
        encryption = get_encryption_service()

        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            account = result.scalar_one_or_none()

            if not account:
                return {"success": False, "error": "Аккаунт не найден"}

            golden_key = encryption.decrypt(account.golden_key_encrypted)
            proxy_string = (
                encryption.decrypt(account.proxy_encrypted)
                if account.proxy_encrypted
                else None
            )

            check_result = await asyncio.to_thread(
                AccountService.validate_golden_key,
                golden_key,
                proxy_string,
                timeout=20,
                attempts=3,
                ip_timeout=2,
            )

            if check_result["success"]:
                # Оставляем ERROR, пока воркеры не подключатся: иначе придёт повторное уведомление.
                if activate_on_success:
                    account.status = AccountStatus.ACTIVE
                    account.status_message = None
                working_proxy = check_result.get("working_proxy")
                if working_proxy and working_proxy != proxy_string:
                    account.proxy_encrypted = encryption.encrypt(working_proxy)
                if check_result.get("username") and check_result["username"] != account.username:
                    account.username = check_result["username"]
            else:
                account.status = AccountStatus.ERROR
                account.status_message = "Аккаунт недоступен."
                check_result["error"] = account.status_message

            account.last_checked_at = datetime.now(timezone.utc)
            await session.commit()

            check_result["account"] = account
            return check_result

    @staticmethod
    async def toggle_pause(account_id: int, telegram_id: int) -> Optional[FunPayAccount]:
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            account = result.scalar_one_or_none()

            if not account:
                return None

            if account.status == AccountStatus.PAUSED:
                account.status = AccountStatus.ACTIVE
                account.status_message = None
            else:
                account.status = AccountStatus.PAUSED
                account.status_message = "Приостановлен пользователем"

            return account

    @staticmethod
    async def set_paused(
        account_id: int,
        telegram_id: int,
        *,
        paused: bool,
    ) -> Optional[FunPayAccount]:
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            account = result.scalar_one_or_none()

            if not account:
                return None

            account.status = AccountStatus.PAUSED if paused else AccountStatus.ACTIVE
            account.status_message = None
            await session.commit()
            return account

    @staticmethod
    async def delete_account(account_id: int, telegram_id: int) -> bool:
        secret_reference: str | None = None
        async with get_session() as session:
            result = await session.execute(
                select(FunPayAccount)
                .where(FunPayAccount.id == account_id)
                .where(FunPayAccount.user_id == telegram_id)
            )
            account = result.scalar_one_or_none()

            if not account:
                return False

            username = account.username
            secret_reference = account.golden_key_encrypted
            await session.delete(account)
            logger.info(f"Удалён аккаунт {username}")

        try:
            get_encryption_service().delete_secret(secret_reference)
        except Exception:
            logger.warning(
                "Не удалось удалить секрет удалённого аккаунта %s",
                account_id,
            )
        return True

    @staticmethod
    def get_decrypted_key(account: FunPayAccount) -> str:
        encryption = get_encryption_service()
        return encryption.decrypt(account.golden_key_encrypted)

    @staticmethod
    def get_masked_proxy(proxy_string: str) -> str:
        if not proxy_string:
            return "Не установлен"
        return "••••••••"


async def migrate_golden_keys_to_secret_store() -> int:
    encryption = get_encryption_service()
    created_references: list[str] = []
    migrated = 0

    try:
        async with get_session() as session:
            result = await session.execute(select(FunPayAccount))
            for account in result.scalars():
                stored_value = account.golden_key_encrypted
                if encryption.is_secret_reference(stored_value):
                    continue

                try:
                    golden_key = encryption.decrypt(stored_value)
                except ValueError:
                    logger.error(
                        "Не удалось перенести Golden Key аккаунта %s: "
                        "старое значение повреждено",
                        account.id,
                    )
                    continue
                reference = encryption.store_secret(golden_key)
                created_references.append(reference)
                account.golden_key_encrypted = reference
                migrated += 1
    except Exception:
        for reference in created_references:
            encryption.delete_secret(reference)
        raise

    if migrated:
        logger.info("Golden Key перенесены в защищённое хранилище: %s", migrated)
    return migrated
