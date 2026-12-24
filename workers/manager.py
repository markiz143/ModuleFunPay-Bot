import concurrent.futures
import json
import logging
import os
import threading
import time

from bot.config import config
from database.models import FunPayAccount, AccountSettings, WorkerState, AccountStatus
from database.session import get_session_sync
from plugin_platform import registry
from services.encryption_service import get_encryption_service
from services.async_runtime import runtime as async_runtime
from funpay_api.account import Account, parse_proxy
from workers.account_health import (
    is_definitive_account_error,
    mark_account_available,
    mark_account_unavailable,
)

logger = logging.getLogger("workers.manager")

STARTUP_CONNECT_ATTEMPTS = 3


def _initialize_funpay_account(golden_key: str, proxy: dict) -> Account:
    last_error: Exception | None = None
    for attempt in range(1, STARTUP_CONNECT_ATTEMPTS + 1):
        fp_account = Account(golden_key=golden_key, proxy=proxy)
        try:
            fp_account.get()
            return fp_account
        except Exception as error:
            last_error = error
            if is_definitive_account_error(error) or attempt == STARTUP_CONNECT_ATTEMPTS:
                break
            logger.warning(
                "Временная ошибка подключения к FunPay, повтор %s/%s: %s",
                attempt,
                STARTUP_CONNECT_ATTEMPTS,
                error,
            )
            time.sleep(attempt * 2)
    assert last_error is not None
    raise last_error


class WorkerManager:
    def __init__(self):
        self.bot = None
        self._stop_event = threading.Event()
        self._account_workers: dict[int, dict] = {}
        self._workers_lock = threading.RLock()
        self._async_futures: list[concurrent.futures.Future] = []
        self._fingerprints: dict[int, tuple] = {}
        self._fingerprints_lock = threading.Lock()

    def start_all(self, bot):
        self.bot = bot
        self._stop_event.clear()

        accounts = self._get_active_accounts()
        logger.info(f"Найдено {len(accounts)} активных аккаунтов для воркеров")

        try:
            review_threshold = max(
                1,
                int(os.getenv("SCALE_REVIEW_ACCOUNT_THRESHOLD", "40")),
            )
        except ValueError:
            review_threshold = 40
        if len(accounts) >= review_threshold:
            logger.warning(
                "Активных аккаунтов %s: пора провести нагрузочную проверку "
                "перед дальнейшим ростом",
                len(accounts),
            )

        for acc_id, acc_data in accounts.items():
            self._start_account_workers(acc_id, acc_data)

        from workers.session_refresher import session_refresh_loop
        self._async_futures.append(
            async_runtime.submit(session_refresh_loop(self, self._stop_event))
        )

        from workers.scheduled import scheduled_loop
        self._async_futures.append(
            async_runtime.submit(scheduled_loop(self, self._stop_event))
        )

        from workers.auto_refund import auto_refund_loop
        self._async_futures.append(
            async_runtime.submit(auto_refund_loop(self, self._stop_event))
        )

        if getattr(config, "BOT_ROLE", "all") == "worker":
            self._start_remote_control()

        logger.info("Все воркеры запущены")

    RECONCILE_INTERVAL_SEC = 60.0

    def _account_fingerprints(self) -> dict[int, tuple]:
        with get_session_sync() as session:
            query = session.query(
                FunPayAccount.id,
                FunPayAccount.golden_key_encrypted,
                FunPayAccount.proxy_encrypted,
            ).filter(
                FunPayAccount.status.in_((
                    AccountStatus.ACTIVE,
                    AccountStatus.WARNING,
                    AccountStatus.ERROR,
                )),
            )
            if config.TOTAL_SHARDS > 1:
                query = query.filter(FunPayAccount.id % config.TOTAL_SHARDS == config.SHARD_ID)
            return {int(row[0]): (row[1], row[2]) for row in query.all()}

    def _start_remote_control(self) -> None:
        from services.worker_control import WorkerControlListener

        try:
            fingerprints = self._account_fingerprints()
        except Exception:
            logger.exception("Не удалось прочитать аккаунты для сверки")
            fingerprints = {}
        with self._fingerprints_lock:
            self._fingerprints = fingerprints
        WorkerControlListener(self._restart_and_track, self._stop_event).start()
        threading.Thread(target=self._reconcile_loop, name="worker-reconcile", daemon=True).start()

    def _restart_and_track(self, account_id: int) -> bool:
        result = self.restart_account(account_id)
        try:
            current = self._account_fingerprints().get(int(account_id))
        except Exception:
            return result
        with self._fingerprints_lock:
            if current is None:
                self._fingerprints.pop(int(account_id), None)
            else:
                self._fingerprints[int(account_id)] = current
        return result

    def reconcile(self) -> list[int]:
        current = self._account_fingerprints()
        with self._fingerprints_lock:
            known = dict(self._fingerprints)
            self._fingerprints = dict(current)
        with self._workers_lock:
            running = set(self._account_workers)
        targets = [acc_id for acc_id, print_ in current.items() if known.get(acc_id) != print_]
        targets += [acc_id for acc_id in known if acc_id not in current and acc_id in running]
        for acc_id in sorted(set(targets)):
            if self._stop_event.is_set():
                break
            logger.info("[%s] Сверка с базой: аккаунт изменён — перезапуск воркеров", acc_id)
            try:
                self.restart_account(acc_id)
            except Exception:
                logger.exception("[%s] Перезапуск при сверке не удался", acc_id)
        return sorted(set(targets))

    def _reconcile_loop(self) -> None:
        while not self._stop_event.wait(self.RECONCILE_INTERVAL_SEC):
            try:
                self.reconcile()
            except Exception:
                logger.exception("Сверка аккаунтов с базой не удалась")

    def stop_all(self, timeout: float = 30.0):
        import time
        logger.info("Остановка всех воркеров...")
        self._stop_event.set()
        start_time = time.time()

        with self._workers_lock:
            for acc_id in list(self._account_workers.keys()):
                remaining = max(0.0, timeout - (time.time() - start_time))
                self._stop_account_workers(acc_id, timeout=remaining)

            for acc_id, workers in list(self._account_workers.items()):
                for worker_name, worker_obj in workers.items():
                    remaining_timeout = max(0.0, timeout - (time.time() - start_time))
                    is_thread_like = (
                        isinstance(worker_obj, threading.Thread)
                        or (hasattr(worker_obj, "is_alive") and hasattr(worker_obj, "join"))
                    )
                    if is_thread_like and worker_obj.is_alive():
                        worker_obj.join(timeout=remaining_timeout)
                        if worker_obj.is_alive():
                            logger.warning(
                                f"[{acc_id}] Thread {worker_name} не остановился за {timeout}s"
                            )
                    elif isinstance(worker_obj, concurrent.futures.Future) and not worker_obj.done():
                        try:
                            worker_obj.result(timeout=remaining_timeout)
                        except concurrent.futures.TimeoutError:
                            logger.warning(
                                f"[{acc_id}] Async worker {worker_name} не завершился за {timeout}s, cancel"
                            )
                            worker_obj.cancel()
                        except Exception as e:
                            logger.debug(f"[{acc_id}] Async worker {worker_name} exited: {e}")

            self._account_workers.clear()

            for fut in self._async_futures:
                try:
                    fut.result(timeout=max(0.0, timeout - (time.time() - start_time)))
                except concurrent.futures.TimeoutError:
                    logger.warning("Async-воркер не завершился за timeout, cancelling")
                    fut.cancel()
                except Exception as e:
                    logger.warning(f"Async-воркер завершился с ошибкой: {e}")
            self._async_futures.clear()

            elapsed = time.time() - start_time
            logger.info(f"Все воркеры остановлены за {elapsed:.2f}s")

    def restart_account(self, account_id: int) -> bool:
        logger.info(f"Перезапуск воркеров для аккаунта {account_id}")

        with self._workers_lock:
            stopped = False
            for attempt, timeout in enumerate((30.0, 10.0, 10.0), start=1):
                if self._stop_account_workers(account_id, timeout=timeout):
                    stopped = True
                    break
                logger.warning(
                    "[%s] Старые критические воркеры ещё завершаются; "
                    "повтор безопасной остановки %s/3",
                    account_id,
                    attempt,
                )

            if not stopped:
                logger.critical(
                    "[%s] Критические воркеры не завершились после повторных "
                    "попыток; выполняется чистый перезапуск процесса",
                    account_id,
                )
                # Вторую копию воркеров запускать нельзя: процесс перезапустит systemd.
                os._exit(77)
                return False

            self._account_workers.pop(account_id, None)

            accounts = self._get_active_accounts(account_id=account_id)
            if account_id not in accounts:
                logger.warning(
                    "[%s] Аккаунт не запущен: неактивен либо без ключа/прокси",
                    account_id,
                )
                return False

            if not self._start_account_workers(account_id, accounts[account_id]):
                logger.error("[%s] Новый комплект воркеров не запущен", account_id)
                return False

            if not self.account_workers_running(account_id):
                logger.critical(
                    "[%s] Критические воркеры завершились сразу после запуска; "
                    "выполняется чистый перезапуск процесса",
                    account_id,
                )
                os._exit(78)
                return False

            logger.info("[%s] Все критические воркеры успешно перезапущены", account_id)
            return True

    def account_workers_running(self, account_id: int) -> bool:
        with self._workers_lock:
            worker = self._account_workers.get(account_id)
            if not worker:
                return False
            stop_event = worker.get("stop")
            if stop_event is None or stop_event.is_set():
                return False
            for worker_name in ("poller", "priority_events"):
                future = worker.get(worker_name)
                if future is None or not hasattr(future, "done") or future.done():
                    return False
            return True

    def get_account(self, account_id: int):
        worker = self._account_workers.get(account_id)
        if worker:
            return worker.get("fp_account")
        return None

    def _get_active_accounts(self, account_id: int | None = None) -> dict:
        encryption = get_encryption_service()
        accounts = {}

        with get_session_sync() as session:
            query = session.query(FunPayAccount).filter(
                FunPayAccount.status.in_((
                    AccountStatus.ACTIVE,
                    AccountStatus.WARNING,
                    AccountStatus.ERROR,
                )),
            )
            if account_id:
                query = query.filter(FunPayAccount.id == account_id)
            if config.TOTAL_SHARDS > 1:
                query = query.filter(
                    FunPayAccount.id % config.TOTAL_SHARDS == config.SHARD_ID
                )

            for acc in query.all():
                try:
                    golden_key = encryption.decrypt(acc.golden_key_encrypted)
                except Exception:
                    logger.warning(f"Не удалось расшифровать ключ аккаунта {acc.id}")
                    mark_account_unavailable(
                        account_id=acc.id,
                        user_id=acc.user_id,
                        account_name=acc.username or f"account_{acc.id}",
                        bot=self.bot,
                        error="Не удалось расшифровать golden_key. Нужно обновить ключ FunPay.",
                    )
                    continue

                proxy = None
                if acc.proxy_encrypted:
                    try:
                        proxy_str = encryption.decrypt(acc.proxy_encrypted)
                        proxy = parse_proxy(proxy_str)
                    except Exception:
                        pass

                if not proxy:
                    logger.warning(
                        f"[{acc.id}] Аккаунт пропущен: для FunPay обязателен рабочий прокси"
                    )
                    mark_account_unavailable(
                        account_id=acc.id,
                        user_id=acc.user_id,
                        account_name=acc.username or f"account_{acc.id}",
                        bot=self.bot,
                        error="Прокси не указан или не удалось расшифровать прокси.",
                    )
                    continue

                settings = session.query(AccountSettings).filter_by(
                    account_id=acc.id
                ).first()

                accounts[acc.id] = {
                    "user_id": acc.user_id,
                    "username": acc.username or f"account_{acc.id}",
                    "golden_key": golden_key,
                    "proxy": proxy,
                    "settings": settings,
                }

        return accounts

    def _start_account_workers(self, account_id: int, acc_data: dict) -> bool:
        if getattr(config, "SAFE_TEST_MODE", False) is True:
            logger.warning(
                "[%s] SAFE_TEST_MODE: воркеры FunPay не запускаются (тестовый бот)",
                account_id,
            )
            return False
        if account_id in self._account_workers:
            if not self._stop_account_workers(account_id):
                logger.error(
                    "[%s] Новый комплект воркеров не запущен: старый ARK-воркер ещё работает",
                    account_id,
                )
                return False

        stop_event = threading.Event()

        try:
            fp_account = _initialize_funpay_account(
                acc_data["golden_key"],
                acc_data["proxy"],
            )
            mark_account_available(account_id)
            logger.info(f"Аккаунт {account_id} ({fp_account.username}) инициализирован")
        except Exception as e:
            logger.error(f"Не удалось инициализировать аккаунт {account_id}: {e}")
            mark_account_unavailable(
                account_id=account_id,
                user_id=acc_data["user_id"],
                account_name=acc_data.get("username", f"account_{account_id}"),
                bot=self.bot,
                error=e,
            )
            return False

        worker_info = {
            "fp_account": fp_account,
            "user_id": acc_data["user_id"],
            "stop": stop_event,
        }
        # Регистрируем до восстановления задач: они начнутся сразу.
        self._account_workers[account_id] = worker_info

        worker_state = self._load_worker_state(account_id)

        from workers.priority_event_worker import priority_event_worker_loop
        priority_fut = async_runtime.submit(
            priority_event_worker_loop(
                self,
                account_id,
                fp_account,
                acc_data["user_id"],
                stop_event,
            )
        )
        worker_info["priority_events"] = priority_fut
        self._async_futures.append(priority_fut)

        from workers.funpay_chat_outbox import funpay_chat_outbox_loop
        chat_outbox_fut = async_runtime.submit(
            funpay_chat_outbox_loop(
                self,
                account_id,
                fp_account,
                acc_data["user_id"],
                stop_event,
            )
        )
        worker_info["funpay_chat_outbox"] = chat_outbox_fut
        self._async_futures.append(chat_outbox_fut)

        from workers.account_poller import account_poller_loop
        poller_fut = async_runtime.submit(
            account_poller_loop(self, account_id, fp_account, acc_data["user_id"], worker_state, stop_event)
        )
        worker_info["poller"] = poller_fut
        self._async_futures.append(poller_fut)

        from workers.reliability_watchdog import reliability_watchdog_loop
        reliability_fut = async_runtime.submit(
            reliability_watchdog_loop(
                self,
                account_id,
                acc_data["user_id"],
                stop_event,
                priority_fut,
                poller_fut,
            )
        )
        worker_info["reliability_watchdog"] = reliability_fut
        self._async_futures.append(reliability_fut)

        from workers.auto_raise import auto_raise_loop
        raiser_fut = async_runtime.submit(
            auto_raise_loop(self, account_id, fp_account, acc_data["user_id"], stop_event)
        )
        worker_info["raiser"] = raiser_fut
        self._async_futures.append(raiser_fut)

        from workers.order_reminder import order_reminder_loop
        reminder_fut = async_runtime.submit(
            order_reminder_loop(self, account_id, fp_account, acc_data["user_id"], stop_event)
        )
        worker_info["reminder"] = reminder_fut
        self._async_futures.append(reminder_fut)

        from workers.auto_withdrawal import auto_withdrawal_loop
        withdrawal_fut = async_runtime.submit(
            auto_withdrawal_loop(self, account_id, fp_account, acc_data["user_id"], stop_event)
        )
        worker_info["withdrawal"] = withdrawal_fut
        self._async_futures.append(withdrawal_fut)

        for plugin in registry.plugins():
            for loop in plugin.spec.account_loops:
                try:
                    loop_fut = async_runtime.submit(
                        loop.run(self, account_id, fp_account, acc_data["user_id"], stop_event)
                    )
                    worker_info[loop.name] = loop_fut
                    self._async_futures.append(loop_fut)
                except Exception as e:
                    logger.warning(f"[{account_id}] Не удалось запустить {plugin.name} ({loop.name}): {e}")

        self._account_workers[account_id] = worker_info
        self._update_worker_state(account_id, is_running=True)
        return self.account_workers_running(account_id)

    def _stop_account_workers(self, account_id: int, timeout: float = 30.0):
        worker = self._account_workers.get(account_id)
        if not worker:
            return True

        stop_event = worker.get("stop")
        if stop_event is not None and hasattr(stop_event, "set"):
            stop_event.set()
        critical_futures = {}
        critical_names = ["priority_events", "reliability_watchdog", "poller"]
        critical_names += [
            loop.name for plugin in registry.plugins() for loop in plugin.spec.account_loops if loop.wait_on_stop
        ]
        for worker_name in critical_names:
            future = worker.get(worker_name)
            if future is None or not hasattr(future, "result"):
                continue
            critical_futures[future] = worker_name

        done, not_done = concurrent.futures.wait(
            tuple(critical_futures),
            timeout=max(0.0, float(timeout)),
        )
        for future in done:
            worker_name = critical_futures[future]
            try:
                future.result()
            except Exception as error:
                logger.debug(
                    "[%s] %s exited while stopping: %s",
                    account_id,
                    worker_name,
                    error,
                )
        for future in not_done:
            logger.warning(
                "[%s] %s did not stop before shared restart timeout",
                account_id,
                critical_futures[future],
            )
        if not_done:
            return False
        try:
            self._update_worker_state(account_id, is_running=False)
        except Exception as e:
            logger.debug(f"[{account_id}] Worker state update failed during stop: {e}")
        logger.info(f"Воркеры аккаунта {account_id} остановлены")
        return True

    def _load_worker_state(self, account_id: int) -> dict:
        with get_session_sync() as session:
            state = session.query(WorkerState).filter_by(account_id=account_id).first()
            if not state:
                return {}
            known_ids = {}
            if state.known_order_ids:
                try:
                    loaded = json.loads(state.known_order_ids)
                    if isinstance(loaded, list):
                        known_ids = {oid: "unknown" for oid in loaded}
                    else:
                        known_ids = loaded
                except (json.JSONDecodeError, TypeError):
                    pass
            greeted_ids = []
            if state.greeted_chat_ids:
                try:
                    greeted_ids = json.loads(state.greeted_chat_ids)
                except (json.JSONDecodeError, TypeError):
                    pass
            chat_last_msg = {}
            if state.chat_last_msg:
                try:
                    loaded = json.loads(state.chat_last_msg)
                    chat_last_msg = {int(k): v for k, v in loaded.items()}
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
            return {
                "last_chat_tag": state.last_chat_tag,
                "last_order_tag": state.last_order_tag,
                "known_order_ids": known_ids,
                "greeted_chat_ids": greeted_ids,
                "chat_last_msg": chat_last_msg,
                "polled_at": state.polled_at,
            }

    @staticmethod
    def _update_worker_state(account_id: int, is_running: bool = False, **kwargs):
        with get_session_sync() as session:
            state = session.query(WorkerState).filter_by(account_id=account_id).first()
            if not state:
                state = WorkerState(account_id=account_id)
                session.add(state)
            state.is_running = is_running
            for key, value in kwargs.items():
                if hasattr(state, key):
                    setattr(state, key, value)

    @staticmethod
    def save_runner_state(account_id: int, runner_state: dict):
        with get_session_sync() as session:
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
