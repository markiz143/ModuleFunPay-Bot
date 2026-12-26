import asyncio
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from colorama import init as colorama_init, Fore, Style

from bot.config import config
from database.session import init_db, close_db
from plugin_platform import core_update
from plugin_platform.installer import cleanup as cleanup_plugins, restart_needed as plugins_changed
from services.redis_client import (
    get_redis,
    close_sync as close_redis_sync,
    is_available as redis_available,
)
from services.async_runtime import runtime as async_runtime

LOG_DIR = Path(os.getenv("LOG_DIR") or Path(__file__).parent.parent / "logs")


def restart_needed() -> bool:
    return plugins_changed() or core_update.restart_needed()


class _ShardFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.shard_id = config.SHARD_ID
        return True


def process_log_suffix() -> str:
    if config.BOT_ROLE == "ui":
        return "-ui"
    if config.BOT_ROLE == "worker":
        return f"-worker{config.SHARD_ID}"
    return ""


def setup_logging():
    suffix = process_log_suffix()
    shard_prefix = (
        f"{Fore.MAGENTA}[{suffix.lstrip('-')}]{Style.RESET_ALL} " if suffix else ""
    )
    log_format = (
        f"{Fore.CYAN}%(asctime)s{Style.RESET_ALL} | "
        f"%(levelname)s | "
        f"{shard_prefix}"
        f"{Fore.YELLOW}%(name)s{Style.RESET_ALL} | "
        f"%(message)s"
    )
    log_level = logging.DEBUG if config.DEBUG else logging.INFO
    logging.basicConfig(
        level=log_level,
        format=log_format,
        datefmt="%H:%M:%S",
        handlers=[logging.NullHandler()] if core_update.home() else None,
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    if not any(
        getattr(handler, "_module_funpay_file_handler", False)
        for handler in root_logger.handlers
    ):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            LOG_DIR / f"module-funpay{suffix}.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler._module_funpay_file_handler = True
        file_handler.setLevel(log_level)
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
            datefmt="%d.%m.%Y %H:%M:%S",
        ))
        root_logger.addHandler(file_handler)
    from services.observability import configure_order_log_file
    configure_order_log_file(LOG_DIR, suffix=suffix)
    root_logger.addFilter(_ShardFilter())
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("requests").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.WARNING)


async def startup():
    logger = logging.getLogger("main")

    logger.info("Инициализация базы данных...")
    await init_db()
    logger.info("База данных готова")

    from services.account_service import migrate_golden_keys_to_secret_store

    migrated = await migrate_golden_keys_to_secret_store()
    if migrated:
        logger.info("Защищённое хранилище: перенесено аккаунтов %s", migrated)

    logger.info("Проверка Redis...")
    if redis_available():
        r = get_redis()
        try:
            info = r.info("server")
            logger.info(f"Redis готов: {info.get('redis_version', '?')} @ {config.REDIS_URL}")
        except Exception as e:
            logger.warning(f"Redis info call failed: {e}")
    else:
        logger.warning(
            "Redis недоступен — бот продолжит работу, но FSM/кэши отключены"
        )


async def prepare_telegram(bot, attempts: int = 8):
    logger = logging.getLogger("main")
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            me = await asyncio.wait_for(bot.get_me(), timeout=12)
            await asyncio.wait_for(
                bot.delete_webhook(drop_pending_updates=True),
                timeout=12,
            )
            return me
        except Exception as exc:
            last_error = exc
            if attempt >= attempts:
                break
            logger.warning(
                "Telegram пока недоступен напрямую, повтор %s/%s через 2 сек.",
                attempt,
                attempts,
            )
            await asyncio.sleep(2)

    raise RuntimeError("Telegram не ответил после повторных попыток") from last_error


def _run_worker_process(bot, worker_manager, logger) -> None:
    async def check_telegram():
        return await asyncio.wait_for(bot.get_me(), timeout=30)

    try:
        identity = async_runtime.submit(check_telegram()).result(timeout=60)
        logger.info("Воркер-процесс: отправка сообщений через @%s", identity.username)
    except Exception as exc:
        logger.warning("Telegram пока не ответил воркер-процессу: %s", type(exc).__name__)

    if config.SAFE_TEST_MODE is True:
        logger.warning("SAFE_TEST_MODE: воркеры FunPay не запускаются")
    else:
        worker_manager.start_all(bot)
        logger.info(
            "%sВоркеры шарда %s/%s запущены%s",
            Fore.GREEN, config.SHARD_ID, config.TOTAL_SHARDS, Style.RESET_ALL,
        )

    from services.memory_hygiene import start_memory_hygiene

    start_memory_hygiene()
    while not restart_needed():
        time.sleep(1)
    _before_restart(logger)


def _before_restart(logger) -> None:
    logger.info("Плагины или версия изменились: перезапуск")
    time.sleep(3)


def _start_again() -> None:
    arguments = [sys.executable, "-m", "bot.main"]
    logging.shutdown()
    sys.stdout.flush()
    if core_update.home():
        os._exit(core_update.RESTART_CODE)
    if sys.platform == "win32":
        import subprocess

        subprocess.Popen(arguments, cwd=Path(__file__).parent.parent)
        os._exit(0)
    os.execv(sys.executable, arguments)


def _start_plugin_runtimes(bot, started: list, logger) -> None:
    from plugin_platform import registry

    for plugin in registry.plugins():
        for create in plugin.spec.runtimes:
            try:
                runtime = create(bot)
                async_runtime.submit(runtime.start()).result(timeout=30)
            except Exception:
                logger.exception("Plugin %s: background job did not start", plugin.slug)
            else:
                started.append(runtime)


def main():
    colorama_init()

    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    setup_logging()
    logger = logging.getLogger("main")

    # Секреты вычищаются перед отправкой.
    from services.observability import init_sentry
    init_sentry()

    print(f"""
{Fore.CYAN}╔══════════════════════════════════════════╗
║     {Fore.YELLOW}SALUT BOT FUNPAY{Fore.CYAN}                     ║
║     {Fore.WHITE}v2.0.0 (aiogram 3){Fore.CYAN}                   ║
╚══════════════════════════════════════════╝{Style.RESET_ALL}
    """)

    try:
        config.validate()
    except ValueError as e:
        logger.error(f"Ошибка конфигурации: {e}")
        return

    async_runtime.start()
    logger.info("AsyncRuntime запущен")

    role = config.BOT_ROLE
    if role != "worker":
        cleanup_plugins()
    logger.info(
        "Роль процесса: %s (шард %s из %s)", role, config.SHARD_ID, config.TOTAL_SHARDS,
    )

    # Несколько процессов стартуют вместе: база готовится по одному.
    from services.redis_locks import redis_lock

    try:
        with redis_lock("startup-bootstrap", ttl=600, wait=600):
            fut = async_runtime.submit(startup())
            fut.result(timeout=300)
    except Exception as e:
        logger.error(f"Ошибка инициализации: {type(e).__name__}: {e!r}", exc_info=True)
        async_runtime.stop()
        return

    from telegram.bot import create_bot, create_dispatcher
    bot = create_bot()
    dp = None if role == "worker" else create_dispatcher(config.REDIS_URL)

    worker_manager = None
    plugin_runtimes: list = []
    polling_future = None
    keepwarm_future = None
    try:
        if role == "ui":
            from services.remote_workers import RemoteWorkerManager
            worker_manager = RemoteWorkerManager()
        else:
            from workers.manager import WorkerManager
            worker_manager = WorkerManager()

        if role == "worker":
            _run_worker_process(bot, worker_manager, logger)
            return

        dp["worker_manager"] = worker_manager

        telegram_check = async_runtime.submit(prepare_telegram(bot))
        try:
            telegram_identity = telegram_check.result(timeout=240)
        except Exception as exc:
            telegram_check.cancel()
            raise RuntimeError("Telegram недоступен с этого сервера") from exc

        core_update.started()
        safe_test_mode = config.SAFE_TEST_MODE is True
        if safe_test_mode:
            logger.warning(
                "SAFE_TEST_MODE: воркеры FunPay НЕ запускаются (только интерфейс бота)"
            )
        else:
            _start_plugin_runtimes(bot, plugin_runtimes, logger)

        polling_future = async_runtime.submit(
            dp.start_polling(
                bot,
                close_bot_session=False,
                handle_signals=False,
            )
        )
        from telegram.connection_keepwarm import keep_telegram_connections_warm

        keepwarm_future = async_runtime.submit(keep_telegram_connections_warm(bot))
        from telegram.bot_profile import setup_bot_profile

        async_runtime.submit(setup_bot_profile(bot))
        from plugin_platform import licensing

        async_runtime.submit(licensing.run(bot))
        async_runtime.submit(core_update.run())
        logger.info("Telegram подключён: @%s", telegram_identity.username)
        logger.info(f"{Fore.GREEN}Бот запущен! Нажмите Ctrl+C для остановки.{Style.RESET_ALL}")

        if not safe_test_mode:
            worker_manager.start_all(bot)
            logger.info(f"{Fore.GREEN}Workers запущены{Style.RESET_ALL}")

        from services.memory_hygiene import start_memory_hygiene

        start_memory_hygiene()

        while not restart_needed():
            if polling_future.done():
                try:
                    polling_future.result()
                except Exception as exc:
                    raise RuntimeError("Telegram polling аварийно остановлен") from exc
                raise RuntimeError("Telegram polling неожиданно завершён")
            time.sleep(1)
        _before_restart(logger)

    except KeyboardInterrupt:
        logger.info("Остановка бота...")
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")
    finally:
        if worker_manager:
            worker_manager.stop_all()

        for runtime in plugin_runtimes:
            try:
                async_runtime.submit(runtime.stop()).result(timeout=15)
            except Exception:
                logger.exception("A plugin runtime did not stop")

        if keepwarm_future is not None and not keepwarm_future.done():
            keepwarm_future.cancel()

        if polling_future is not None and not polling_future.done():
            try:
                stop_fut = async_runtime.submit(dp.stop_polling())
                stop_fut.result(timeout=10)
            except Exception:
                pass

        try:
            bot_close_fut = async_runtime.submit(bot.session.close())
            bot_close_fut.result(timeout=10)
        except Exception:
            pass

        try:
            close_fut = async_runtime.submit(close_db())
            close_fut.result(timeout=10)
        except Exception:
            pass

        async_runtime.stop()
        close_redis_sync()
        logger.info("Бот остановлен")
        if restart_needed():
            _start_again()
        # Зависший запрос не держит выключение: невыполненное уже записано в базу.
        if core_update.home() or os.getenv("INVOCATION_ID") or os.getenv("SYSTEMD_EXEC_PID"):
            os._exit(0)


if __name__ == "__main__":
    main()
