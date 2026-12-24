# ruff: noqa: S608

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Connection

CATEGORY_LOG_LIMIT = 100
CATEGORY_BITS: dict[str, int] = {
    "orders": 1 << 0,
    "system": 1 << 1,
    "errors": 1 << 2,
    "rentals": 1 << 3,
    "sales": 1 << 4,
    "offline": 1 << 5,
}


@dataclass(frozen=True)
class LogCategories:
    table: str
    names: tuple[str, ...]
    of: Callable[[str | None, dict[str, Any], Any], Iterable[str]]
    details_column: str = "details_json"

    def mask(self, action: str | None, details: Mapping[str, Any] | str | None = None, order_id: Any = None) -> int:
        return sum(CATEGORY_BITS[name] for name in set(self.of(action, parse_details(details), order_id)))

    def matches(self, category: str, action: str | None, details: Mapping[str, Any] | str | None = None, *,
                order_id: Any = None, retention_mask: int | None = None) -> bool:
        if category == "all":
            return True
        if category not in self.names:
            return False
        mask = self.mask(action, details, order_id) if retention_mask is None else retention_mask
        return bool(mask & CATEGORY_BITS[category])


def parse_details(details: Mapping[str, Any] | str | None) -> dict[str, Any]:
    if isinstance(details, Mapping):
        return dict(details)
    if not isinstance(details, str) or not details:
        return {}
    try:
        parsed = json.loads(details)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def classify_rows(model: Any, categories: LogCategories) -> None:
    def classify(_mapper, _connection, target) -> None:
        target.retention_mask = categories.mask(
            target.action, getattr(target, categories.details_column), getattr(target, "order_id", None))

    event.listen(model, "before_insert", classify)
    event.listen(model, "before_update", classify)


def _drop_trigger(connection: Connection, trigger: str, table: str) -> None:
    suffix = f" ON {table}" if connection.dialect.name == "postgresql" else ""
    connection.execute(text(f"DROP TRIGGER IF EXISTS {trigger}{suffix}"))


def limit_rows(connection: Connection, table: str) -> None:
    trigger = f"trg_trim_user_{table}"
    _drop_trigger(connection, f"trg_trim_{table}", table)
    _drop_trigger(connection, trigger, table)
    if connection.dialect.name == "postgresql":
        connection.execute(text("""
            CREATE OR REPLACE FUNCTION trim_user_log_rows()
            RETURNS TRIGGER AS $$
            BEGIN
                EXECUTE format(
                    'DELETE FROM %I WHERE account_id = $1 AND id NOT IN '
                    '(SELECT id FROM %I WHERE account_id = $1 '
                    'ORDER BY id DESC LIMIT 100)',
                    TG_TABLE_NAME,
                    TG_TABLE_NAME
                ) USING NEW.account_id;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """))
        connection.execute(text(
            f"CREATE TRIGGER {trigger} AFTER INSERT ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION trim_user_log_rows()"
        ))
    else:
        connection.execute(text(
            f"CREATE TRIGGER {trigger} AFTER INSERT ON {table} BEGIN "
            f"DELETE FROM {table} WHERE account_id = NEW.account_id AND id NOT IN ("
            f"SELECT id FROM {table} WHERE account_id = NEW.account_id ORDER BY id DESC LIMIT 100); END"
        ))


def _trim_sql(categories: LogCategories, account: str) -> str:
    table = categories.table
    kept = " UNION ".join(
        f"SELECT id FROM (SELECT id FROM {table} "
        f"WHERE account_id = {account} AND (retention_mask & {CATEGORY_BITS[name]}) <> 0 "
        f"ORDER BY created_at DESC, id DESC LIMIT {CATEGORY_LOG_LIMIT}) kept_{CATEGORY_BITS[name]}"
        for name in categories.names
    )
    return f"DELETE FROM {table} WHERE account_id = {account} AND retention_mask <> 0 AND id NOT IN ({kept})"


def limit_categories(connection: Connection, categories: LogCategories) -> None:
    table = categories.table
    inspector = inspect(connection)
    if table not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns(table)}
    if "retention_mask" not in columns:
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN retention_mask INTEGER NOT NULL DEFAULT 0"))
    # Старые триггеры не должны удалять строки, пока идёт классификация.
    for trigger in (f"trg_trim_{table}", f"trg_trim_user_{table}", f"trg_category_insert_{table}",
                    f"trg_category_update_{table}", f"trg_category_lock_{table}"):
        _drop_trigger(connection, trigger, table)
    order_column = "order_id" if "order_id" in columns else "NULL"
    rows = connection.execute(text(
        f"SELECT id, action, {categories.details_column} details, {order_column} order_id FROM {table}"
    )).mappings().all()
    for row in rows:
        connection.execute(
            text(f"UPDATE {table} SET retention_mask = :mask WHERE id = :id"),
            {"mask": categories.mask(row["action"], row["details"], row["order_id"]), "id": row["id"]},
        )
    connection.execute(text(
        f"CREATE INDEX IF NOT EXISTS ix_category_history_{table} ON {table} (account_id, created_at DESC, id DESC)"
    ))
    for account_id in connection.execute(text(f"SELECT DISTINCT account_id FROM {table}")).scalars().all():
        connection.execute(text(_trim_sql(categories, ":account_id")), {"account_id": account_id})

    trim = _trim_sql(categories, "NEW.account_id")
    writes = (("INSERT", "insert"), ("UPDATE OF retention_mask", "update"))
    if connection.dialect.name != "postgresql":
        for write, suffix in writes:
            connection.execute(text(
                f"CREATE TRIGGER trg_category_{suffix}_{table} AFTER {write} ON {table} BEGIN {trim}; END"
            ))
        return
    connection.execute(text(f"""
        CREATE OR REPLACE FUNCTION trim_categories_{table}() RETURNS TRIGGER AS $$
        BEGIN
            {trim};
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """))
    connection.execute(text(f"""
        CREATE OR REPLACE FUNCTION lock_categories_{table}() RETURNS TRIGGER AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext(TG_TABLE_NAME), NEW.account_id);
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """))
    connection.execute(text(
        f"CREATE TRIGGER trg_category_lock_{table} BEFORE INSERT OR UPDATE OF retention_mask ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION lock_categories_{table}()"
    ))
    for write, suffix in writes:
        connection.execute(text(
            f"CREATE TRIGGER trg_category_{suffix}_{table} AFTER {write} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION trim_categories_{table}()"
        ))
