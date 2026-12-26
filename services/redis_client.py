from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

import redis
import redis.asyncio as aioredis

from bot.config import config

logger = logging.getLogger("services.redis")

IN_MEMORY = config.REDIS_URL.startswith("memory:")
_memory_server = None


def _memory():
    global _memory_server
    import fakeredis

    if _memory_server is None:
        _memory_server = fakeredis.FakeServer()
    return _memory_server


def make_async_client(url: str, *, decode_responses: bool) -> aioredis.Redis:
    if url.startswith("memory:"):
        import fakeredis

        return fakeredis.FakeAsyncRedis(server=_memory(), decode_responses=decode_responses)
    return aioredis.from_url(url, decode_responses=decode_responses)


def _lasting_folder() -> Path:
    return Path(os.getenv("LOG_DIR") or Path(__file__).resolve().parent.parent / "logs").parent / "memory"


def _lasting_file(key: str) -> Path:
    return _lasting_folder() / (re.sub(r"[^\w-]+", "_", key) + ".json")


def read_lasting(key: str) -> str | None:
    """A copy on disk of a value that has to outlive a restart: the built-in memory does not."""
    if not IN_MEMORY:
        return None
    try:
        return _lasting_file(key).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        logger.warning("Saved value %s not read: %s", key, type(error).__name__)
        return None


def write_lasting(key: str, value: str) -> None:
    if not IN_MEMORY:
        return
    path, temporary = _lasting_file(key), None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(value)
        os.replace(temporary, path)
    except OSError as error:
        logger.warning("Value %s not saved: %s", key, type(error).__name__)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_sync_pool: Optional[redis.ConnectionPool] = None
_sync_client: Optional[redis.Redis] = None
_sync_available: bool = True


def _init_sync() -> None:
    global _sync_pool, _sync_client, _sync_available
    if IN_MEMORY:
        import fakeredis

        _sync_client = fakeredis.FakeRedis(server=_memory(), decode_responses=True)
        return
    try:
        _sync_pool = redis.ConnectionPool.from_url(
            config.REDIS_URL,
            decode_responses=True,
            max_connections=50,
            socket_connect_timeout=3,
            socket_timeout=5,
            health_check_interval=30,
        )
        _sync_client = redis.Redis(connection_pool=_sync_pool)
        _sync_client.ping()
        logger.info(f"Redis (sync) connected: {config.REDIS_URL}")
    except Exception as e:
        _sync_available = False
        _sync_client = None
        logger.warning(f"Redis (sync) unavailable, fallback to DB-only: {e}")


def get_redis() -> Optional[redis.Redis]:
    if _sync_client is None and _sync_available:
        _init_sync()
    if not _sync_available:
        return None
    return _sync_client


_async_pool: Optional[aioredis.ConnectionPool] = None
_async_client: Optional[aioredis.Redis] = None
_async_available: bool = True


async def _init_async() -> None:
    global _async_pool, _async_client, _async_available
    if IN_MEMORY:
        _async_client = make_async_client(config.REDIS_URL, decode_responses=True)
        return
    try:
        _async_pool = aioredis.ConnectionPool.from_url(
            config.REDIS_URL,
            decode_responses=True,
            max_connections=50,
            socket_connect_timeout=3,
            socket_timeout=5,
            health_check_interval=30,
        )
        _async_client = aioredis.Redis(connection_pool=_async_pool)
        await _async_client.ping()
        logger.info(f"Redis (async) connected: {config.REDIS_URL}")
    except Exception as e:
        _async_available = False
        _async_client = None
        logger.warning(f"Redis (async) unavailable, fallback to DB-only: {e}")


async def get_redis_async() -> Optional[aioredis.Redis]:
    if _async_client is None and _async_available:
        await _init_async()
    if not _async_available:
        return None
    return _async_client


def close_sync() -> None:
    global _sync_client, _sync_pool
    if _sync_pool is not None:
        try:
            _sync_pool.disconnect()
        except Exception:
            pass
    _sync_client = None
    _sync_pool = None


async def close_async() -> None:
    global _async_client, _async_pool
    if _async_client is not None:
        try:
            await _async_client.close()
        except Exception:
            pass
    if _async_pool is not None:
        try:
            await _async_pool.disconnect()
        except Exception:
            pass
    _async_client = None
    _async_pool = None


def is_available() -> bool:
    if _sync_client is None:
        _init_sync()
    return _sync_available
