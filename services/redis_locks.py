from __future__ import annotations

import logging
import secrets
import time
from contextlib import contextmanager, asynccontextmanager
from typing import AsyncIterator, Iterator

from services.redis_client import get_redis, get_redis_async

logger = logging.getLogger("services.redis_locks")

# Освобождать только свою блокировку: после TTL её мог взять другой процесс.
_RELEASE_SCRIPT = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
else
    return 0
end
"""


@contextmanager
def redis_lock(name: str, ttl: int = 30, wait: float = 0) -> Iterator[bool]:
    r = get_redis()
    if r is None:
        logger.debug(f"redis_lock({name}): Redis down, fail-open")
        yield True
        return

    key = f"lock:{name}"
    token = secrets.token_hex(16)
    deadline = time.monotonic() + wait
    acquired = False
    try:
        while True:
            if r.set(key, token, nx=True, ex=ttl):
                acquired = True
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        yield acquired
    finally:
        if acquired:
            try:
                r.eval(_RELEASE_SCRIPT, 1, key, token)
            except Exception as e:
                logger.debug(f"redis_lock({name}) release failed: {e}")


@asynccontextmanager
async def redis_lock_async(name: str, ttl: int = 30, wait: float = 0) -> AsyncIterator[bool]:
    r = await get_redis_async()
    if r is None:
        logger.debug(f"redis_lock_async({name}): Redis down, fail-open")
        yield True
        return

    import asyncio
    key = f"lock:{name}"
    token = secrets.token_hex(16)
    deadline = time.monotonic() + wait
    acquired = False
    try:
        while True:
            if await r.set(key, token, nx=True, ex=ttl):
                acquired = True
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        yield acquired
    finally:
        if acquired:
            try:
                await r.eval(_RELEASE_SCRIPT, 1, key, token)
            except Exception as e:
                logger.debug(f"redis_lock_async({name}) release failed: {e}")
