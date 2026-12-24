from __future__ import annotations

import concurrent.futures
import logging
import threading
import time

logger = logging.getLogger("services.remote_workers")


class UiAccountPool:
    RECONCILE_SEC = 60.0
    SESSION_MAX_AGE_SEC = 30 * 60.0
    RETRY_AFTER_FAILURE_SEC = 300.0
    INIT_PARALLELISM = 8

    def __init__(self):
        self._accounts: dict[int, object] = {}
        self._loaded_at: dict[int, float] = {}
        self._fingerprints: dict[int, tuple] = {}
        self._failed_until: dict[int, float] = {}
        self._dirty: set[int] = set()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def get(self, account_id: int):
        with self._lock:
            return self._accounts.get(int(account_id))

    def snapshot(self) -> dict[int, object]:
        with self._lock:
            return dict(self._accounts)

    def refresh(self, account_id: int) -> None:
        with self._lock:
            self._dirty.add(int(account_id))
            self._failed_until.pop(int(account_id), None)
        self._wake.set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ui-account-pool", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _desired_accounts(self) -> dict[int, dict]:
        from database.models import AccountStatus, FunPayAccount
        from database.session import get_session_sync
        from funpay_api.account import parse_proxy
        from services.encryption_service import get_encryption_service

        encryption = get_encryption_service()
        desired: dict[int, dict] = {}
        with get_session_sync() as session:
            rows = session.query(
                FunPayAccount.id,
                FunPayAccount.golden_key_encrypted,
                FunPayAccount.proxy_encrypted,
            ).filter(
                FunPayAccount.status.in_((
                    AccountStatus.ACTIVE,
                    AccountStatus.WARNING,
                    AccountStatus.ERROR,
                ))
            ).all()
        for account_id, key_encrypted, proxy_encrypted in rows:
            try:
                golden_key = encryption.decrypt(key_encrypted)
                proxy = parse_proxy(encryption.decrypt(proxy_encrypted)) if proxy_encrypted else None
            except Exception:
                continue
            if not golden_key or not proxy:
                continue
            desired[int(account_id)] = {
                "golden_key": golden_key,
                "proxy": proxy,
                "fingerprint": (key_encrypted, proxy_encrypted),
            }
        return desired

    def _needs_session(self, account_id: int, data: dict, now: float) -> bool:
        if self._failed_until.get(account_id, 0.0) > now and account_id not in self._dirty:
            return False
        if account_id in self._dirty or account_id not in self._accounts:
            return True
        if self._fingerprints.get(account_id) != data["fingerprint"]:
            return True
        return now - self._loaded_at.get(account_id, 0.0) > self.SESSION_MAX_AGE_SEC

    def _login(self, account_id: int, data: dict) -> None:
        from workers.manager import _initialize_funpay_account

        try:
            account = _initialize_funpay_account(data["golden_key"], data["proxy"])
        except Exception as error:
            with self._lock:
                self._failed_until[account_id] = time.monotonic() + self.RETRY_AFTER_FAILURE_SEC
                self._dirty.discard(account_id)
            logger.warning("[%s] Сессия FunPay для кнопок не открыта: %s", account_id, type(error).__name__)
            return
        with self._lock:
            self._accounts[account_id] = account
            self._loaded_at[account_id] = time.monotonic()
            self._fingerprints[account_id] = data["fingerprint"]
            self._failed_until.pop(account_id, None)
            self._dirty.discard(account_id)

    def sync_once(self) -> list[int]:
        desired = self._desired_accounts()
        now = time.monotonic()
        with self._lock:
            for account_id in [a for a in self._accounts if a not in desired]:
                self._accounts.pop(account_id, None)
                self._loaded_at.pop(account_id, None)
                self._fingerprints.pop(account_id, None)
            for account_id in [a for a in self._dirty if a not in desired]:
                self._dirty.discard(account_id)
            todo = [a for a, data in desired.items() if self._needs_session(a, data, now)]
        if todo:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(self.INIT_PARALLELISM, len(todo)),
                thread_name_prefix="ui-fp-login",
            ) as pool:
                list(pool.map(lambda a: self._login(a, desired[a]), todo))
        return todo

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                loaded = self.sync_once()
                if loaded:
                    logger.info("Сессии FunPay для кнопок обновлены: %s", len(loaded))
            except Exception:
                logger.exception("Пул сессий FunPay для кнопок: ошибка обслуживания")
            self._wake.wait(self.RECONCILE_SEC)


class _PoolView:
    def __init__(self, pool: UiAccountPool):
        self._pool = pool

    def get(self, account_id, default=None):
        account = self._pool.get(account_id)
        return {"fp_account": account} if account is not None else default

    def __contains__(self, account_id) -> bool:
        return self._pool.get(account_id) is not None

    def __getitem__(self, account_id):
        value = self.get(account_id)
        if value is None:
            raise KeyError(account_id)
        return value

    def keys(self):
        return list(self._pool.snapshot())

    def __iter__(self):
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self._pool.snapshot())

    def items(self):
        return [(a, {"fp_account": acc}) for a, acc in self._pool.snapshot().items()]


class RemoteWorkerManager:
    def __init__(self, pool: UiAccountPool | None = None):
        self.bot = None
        self.pool = pool or UiAccountPool()
        self._account_workers = _PoolView(self.pool)

    def start_all(self, bot) -> None:
        self.bot = bot
        self.pool.start()
        logger.info("Режим ui: воркеры FunPay работают в отдельных процессах")

    def stop_all(self, timeout: float = 30.0) -> None:
        self.pool.stop()

    def get_account(self, account_id: int):
        return self.pool.get(account_id)

    def account_workers_running(self, account_id: int) -> bool:
        return self.pool.get(account_id) is not None

    def restart_account(self, account_id: int) -> bool:
        from services.worker_control import publish_restart

        self.pool.refresh(account_id)
        publish_restart(account_id)
        return True
