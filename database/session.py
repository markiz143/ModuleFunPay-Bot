from __future__ import annotations

import contextvars
import os
import logging
from contextlib import asynccontextmanager, contextmanager
from typing import AsyncGenerator, Generator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import AsyncAdaptedQueuePool

from bot.config import config
from database import migrations
from plugin_platform import registry, schema as plugin_schema

logger = logging.getLogger("database.session")


_RAW_URL = config.DATABASE_URL
_ALLOW_SQLITE_FOR_TESTS = (
    os.getenv("SALUT_TEST_MODE") == "1"
    or bool(getattr(config, "TESTING", False))
)
_IS_SQLITE = _RAW_URL.startswith("sqlite")

if _IS_SQLITE and not _ALLOW_SQLITE_FOR_TESTS:
    raise RuntimeError(
        "SQLite разрешён только в тестовом режиме. "
        "Для запуска бота DATABASE_URL должен указывать на PostgreSQL. "
        f"Получено: {_RAW_URL!r}"
    )

if not _IS_SQLITE and not _RAW_URL.startswith("postgresql"):
    raise RuntimeError(
        "DATABASE_URL должен указывать на PostgreSQL. "
        "Ожидается формат 'postgresql://user:pass@host:port/dbname'. "
        f"Получено: {_RAW_URL!r}"
    )

if _IS_SQLITE:
    if _RAW_URL.startswith("sqlite+aiosqlite://"):
        ASYNC_URL = _RAW_URL
        SYNC_URL = _RAW_URL.replace("sqlite+aiosqlite://", "sqlite://", 1)
    else:
        ASYNC_URL = _RAW_URL.replace("sqlite://", "sqlite+aiosqlite://", 1)
        SYNC_URL = _RAW_URL
else:
    if _RAW_URL.startswith("postgresql+asyncpg://"):
        ASYNC_URL = _RAW_URL
    else:
        ASYNC_URL = _RAW_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
        if "postgresql+psycopg2://" in ASYNC_URL:
            ASYNC_URL = ASYNC_URL.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

    if _RAW_URL.startswith("postgresql+psycopg2://"):
        SYNC_URL = _RAW_URL
    elif _RAW_URL.startswith("postgresql+asyncpg://"):
        SYNC_URL = _RAW_URL.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    else:
        SYNC_URL = _RAW_URL.replace("postgresql://", "postgresql+psycopg2://", 1)


# Сумма всех пулов должна помещаться в max_connections PostgreSQL.
def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


DB_ASYNC_POOL_SIZE = _env_int("DB_ASYNC_POOL_SIZE", 5, 1, 100)
DB_ASYNC_MAX_OVERFLOW = _env_int("DB_ASYNC_MAX_OVERFLOW", 0, 0, 100)
DB_SYNC_POOL_SIZE = _env_int("DB_SYNC_POOL_SIZE", 15, 1, 200)
DB_SYNC_MAX_OVERFLOW = _env_int("DB_SYNC_MAX_OVERFLOW", 0, 0, 200)
DB_POOL_TIMEOUT = _env_int("DB_POOL_TIMEOUT", 30, 1, 300)

if _IS_SQLITE:
    engine = create_async_engine(ASYNC_URL, echo=config.DEBUG)
else:
    engine = create_async_engine(
        ASYNC_URL,
        echo=config.DEBUG,
        poolclass=AsyncAdaptedQueuePool,
        pool_size=DB_ASYNC_POOL_SIZE,
        max_overflow=DB_ASYNC_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=1800,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "application_name": "salut_bot_async",
                "statement_timeout": "60000",
            },
            "timeout": 10,
        },
    )

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


if _IS_SQLITE:
    _sync_engine: Engine = create_engine(SYNC_URL, echo=config.DEBUG)
else:
    _sync_engine: Engine = create_engine(
        SYNC_URL,
        echo=config.DEBUG,
        pool_size=DB_SYNC_POOL_SIZE,
        max_overflow=DB_SYNC_MAX_OVERFLOW,
        pool_recycle=1800,
        pool_pre_ping=True,
        pool_timeout=DB_POOL_TIMEOUT,
        connect_args={
            "application_name": "salut_bot_sync",
            "options": "-c statement_timeout=60000",
            "connect_timeout": 10,
        },
    )

_sync_session_factory = sessionmaker(
    bind=_sync_engine,
    class_=Session,
    expire_on_commit=False,
)


# Отдельные пулы, чтобы кнопки не ждали воркеров.

_UI_DB_SCOPE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ui_db_scope", default=False
)


def _pool_env(name: str, default: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(0, min(value, maximum))


_UI_SYNC_POOL_SIZE = _pool_env("UI_DB_SYNC_POOL_SIZE", 6, 30)
_UI_ASYNC_POOL_SIZE = _pool_env("UI_DB_ASYNC_POOL_SIZE", 4, 20)

_ui_sync_engine: Engine | None = None
_ui_sync_session_factory: sessionmaker | None = None
_ui_async_engine = None
_ui_async_session_factory: async_sessionmaker | None = None

if not _IS_SQLITE and _UI_SYNC_POOL_SIZE > 0:
    _ui_sync_engine = create_engine(
        SYNC_URL,
        echo=config.DEBUG,
        pool_size=_UI_SYNC_POOL_SIZE,
        max_overflow=4,
        pool_recycle=1800,
        pool_pre_ping=True,
        pool_timeout=10,
        connect_args={
            "application_name": "salut_bot_ui_sync",
            "options": "-c statement_timeout=60000",
            "connect_timeout": 10,
        },
    )
    _ui_sync_session_factory = sessionmaker(
        bind=_ui_sync_engine,
        class_=Session,
        expire_on_commit=False,
    )

if not _IS_SQLITE and _UI_ASYNC_POOL_SIZE > 0:
    _ui_async_engine = create_async_engine(
        ASYNC_URL,
        echo=config.DEBUG,
        poolclass=AsyncAdaptedQueuePool,
        pool_size=_UI_ASYNC_POOL_SIZE,
        max_overflow=2,
        pool_timeout=10,
        pool_recycle=1800,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "application_name": "salut_bot_ui_async",
                "statement_timeout": "60000",
            },
            "timeout": 10,
        },
    )
    _ui_async_session_factory = async_sessionmaker(
        _ui_async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


def enter_ui_db_scope() -> contextvars.Token:
    return _UI_DB_SCOPE.set(True)


def exit_ui_db_scope(token: contextvars.Token) -> None:
    _UI_DB_SCOPE.reset(token)


@contextmanager
def ui_db_scope() -> Generator[None, None, None]:
    token = enter_ui_db_scope()
    try:
        yield
    finally:
        exit_ui_db_scope(token)


def in_ui_db_scope() -> bool:
    return _UI_DB_SCOPE.get()


def _current_sync_factory():
    if _UI_DB_SCOPE.get() and _ui_sync_session_factory is not None:
        return _ui_sync_session_factory
    return _sync_session_factory


def _current_async_factory():
    if _UI_DB_SCOPE.get() and _ui_async_session_factory is not None:
        return _ui_async_session_factory
    return async_session_factory


async def init_db() -> None:
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT pg_advisory_xact_lock(2140713026)"))
            await conn.execute(text("SET LOCAL lock_timeout = '60s'"))
        registry.plugins()
        await conn.run_sync(migrations.prepare)
        await conn.run_sync(plugin_schema.prepare)


async def close_db() -> None:
    await engine.dispose()
    _sync_engine.dispose()
    if _ui_async_engine is not None:
        await _ui_async_engine.dispose()
    if _ui_sync_engine is not None:
        _ui_sync_engine.dispose()


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with _current_async_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@contextmanager
def get_session_sync():
    session = _current_sync_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
