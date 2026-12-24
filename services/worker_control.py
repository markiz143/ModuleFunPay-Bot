from __future__ import annotations

import json
import logging
import threading
import time
from typing import Callable

from bot.config import config

logger = logging.getLogger("services.worker_control")

CHANNEL = "mfp:workers:control"


def owns_account(account_id: int) -> bool:
    total = max(1, int(config.TOTAL_SHARDS))
    return total == 1 or int(account_id) % total == int(config.SHARD_ID)


def publish_restart(account_id: int) -> bool:
    from services.redis_client import get_redis

    redis = get_redis()
    if redis is None:
        logger.warning(
            "[%s] Redis недоступен: воркеры подхватят изменение при сверке (до 1 мин)",
            account_id,
        )
        return False
    try:
        payload = json.dumps({"action": "restart", "account_id": int(account_id), "at": time.time()})
        receivers = redis.publish(CHANNEL, payload)
        logger.info("[%s] Команда перезапуска отправлена воркерам (получателей: %s)", account_id, receivers)
        return True
    except Exception as error:
        logger.warning("[%s] Не удалось отправить команду воркерам: %s", account_id, error)
        return False


def parse_command(raw) -> tuple[str, int] | None:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        action = str(data.get("action") or "")
        account_id = int(data.get("account_id"))
    except (TypeError, ValueError, AttributeError, json.JSONDecodeError):
        return None
    if action != "restart" or account_id <= 0:
        return None
    return action, account_id


class WorkerControlListener:
    def __init__(self, on_restart: Callable[[int], object], stop_event: threading.Event):
        self._on_restart = on_restart
        self._stop = stop_event
        self._thread: threading.Thread | None = None
        self._busy: set[int] = set()
        self._busy_lock = threading.Lock()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="worker-control", daemon=True)
        self._thread.start()

    def handle(self, raw) -> bool:
        command = parse_command(raw)
        if command is None:
            return False
        _action, account_id = command
        if not owns_account(account_id):
            return False
        with self._busy_lock:
            if account_id in self._busy:
                return False
            self._busy.add(account_id)
        threading.Thread(
            target=self._restart, args=(account_id,), name=f"restart-{account_id}", daemon=True,
        ).start()
        return True

    def _restart(self, account_id: int) -> None:
        try:
            self._on_restart(account_id)
        except Exception:
            logger.exception("[%s] Перезапуск по команде не удался", account_id)
        finally:
            with self._busy_lock:
                self._busy.discard(account_id)

    def _run(self) -> None:
        from services.redis_client import get_redis

        backoff = 1.0
        while not self._stop.is_set():
            redis = get_redis()
            if redis is None:
                self._stop.wait(min(30.0, backoff))
                backoff = min(30.0, backoff * 2)
                continue
            pubsub = None
            try:
                pubsub = redis.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(CHANNEL)
                backoff = 1.0
                logger.info("Канал команд воркеров подключён (шард %s/%s)",
                            config.SHARD_ID, config.TOTAL_SHARDS)
                while not self._stop.is_set():
                    message = pubsub.get_message(timeout=1.0)
                    if message and message.get("type") == "message":
                        self.handle(message.get("data"))
            except Exception as error:
                logger.warning("Канал команд воркеров прерван: %s; переподключение", error)
                self._stop.wait(min(30.0, backoff))
                backoff = min(30.0, backoff * 2)
            finally:
                if pubsub is not None:
                    try:
                        pubsub.close()
                    except Exception:
                        pass
