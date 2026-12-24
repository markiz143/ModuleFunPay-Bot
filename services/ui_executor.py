from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import logging
import os

logger = logging.getLogger("services.ui_executor")

_original_to_thread = asyncio.to_thread
_executor: concurrent.futures.ThreadPoolExecutor | None = None


async def _routed_to_thread(func, /, *args, **kwargs):
    from database.session import in_ui_db_scope

    executor = _executor
    if executor is not None and in_ui_db_scope():
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        return await loop.run_in_executor(executor, functools.partial(ctx.run, func, *args, **kwargs))
    return await _original_to_thread(func, *args, **kwargs)


def install() -> int:
    global _executor
    try:
        size = int(os.getenv("UI_EXECUTOR_MAX_WORKERS", "16"))
    except ValueError:
        size = 16
    size = max(0, min(size, 64))
    if size == 0:
        return 0
    if _executor is None:
        _executor = concurrent.futures.ThreadPoolExecutor(max_workers=size, thread_name_prefix="ui-exec")
    asyncio.to_thread = _routed_to_thread  # type: ignore[assignment]
    logger.info("UI executor installed: %s threads for Telegram updates", size)
    return size


def uninstall() -> None:
    global _executor
    asyncio.to_thread = _original_to_thread  # type: ignore[assignment]
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None
