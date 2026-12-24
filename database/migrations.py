from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from database.log_limits import limit_rows
from database.models import Base

logger = logging.getLogger("database.migrations")

BASELINE = 168
_LIMITED_LOGS = ("auto_refund_logs", "order_reminder_logs")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: Callable[[Connection], None]


def _allow_unknown_columns(connection: Connection) -> None:
    from plugin_platform.registry import NAMESPACE

    if connection.dialect.name != "postgresql":
        return
    inspector = inspect(connection)
    present = set(inspector.get_table_names())
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if mapper.class_.__module__.startswith(NAMESPACE) or table.name not in present:
            continue
        for column in inspector.get_columns(table.name):
            if column["name"] in table.columns or column["nullable"] or column["default"] is not None:
                continue
            quote = connection.dialect.identifier_preparer.quote
            connection.execute(text(
                f"ALTER TABLE {quote(table.name)} ALTER COLUMN {quote(column['name'])} DROP NOT NULL"
            ))


def _worker_polled_at(connection: Connection) -> None:
    if "polled_at" not in {column["name"] for column in inspect(connection).get_columns("worker_states")}:
        kind = "TIMESTAMP WITH TIME ZONE" if connection.dialect.name == "postgresql" else "TIMESTAMP"
        connection.execute(text(f"ALTER TABLE worker_states ADD COLUMN polled_at {kind}"))


MIGRATIONS: tuple[Migration, ...] = (
    Migration(169, "allow_unknown_columns", _allow_unknown_columns),
    Migration(170, "worker_polled_at", _worker_polled_at),
)


class OldDatabaseError(RuntimeError):
    pass


def current_version(connection: Connection) -> int:
    if "schema_version" not in inspect(connection).get_table_names():
        return 0
    return int(connection.execute(text("SELECT MAX(version) FROM schema_version")).scalar() or 0)


def _mark(connection: Connection, version: int, name: str) -> None:
    connection.execute(
        text("INSERT INTO schema_version (version, name) VALUES (:version, :name)"),
        {"version": version, "name": name},
    )


def prepare(connection: Connection) -> None:
    version = current_version(connection)
    is_new = "users" not in inspect(connection).get_table_names()
    if not is_new and version < BASELINE:
        raise OldDatabaseError(
            "База данных от старой версии бота. Сначала запустите с ней версию 1.24, потом эту."
        )
    Base.metadata.create_all(connection)
    if is_new:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        for table in _LIMITED_LOGS:
            limit_rows(connection, table)
        _mark(connection, BASELINE, "baseline")
        version = BASELINE
    for migration in MIGRATIONS:
        if migration.version <= version:
            continue
        migration.up(connection)
        _mark(connection, migration.version, migration.name)
        logger.info("Migration %s applied: %s", migration.version, migration.name)
