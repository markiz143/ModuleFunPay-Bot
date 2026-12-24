from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from plugin_platform import registry

logger = logging.getLogger("plugin_platform.schema")

_LEDGER = """
CREATE TABLE IF NOT EXISTS plugin_migrations (
    slug VARCHAR(40) NOT NULL,
    version INTEGER NOT NULL,
    name VARCHAR(120) NOT NULL,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (slug, version)
)
"""


def add_missing_columns(connection: Connection, table_names: tuple[str, ...]) -> list[str]:
    from database.models import Base

    inspector = inspect(connection)
    present = set(inspector.get_table_names())
    preparer = connection.dialect.identifier_preparer
    added: list[str] = []
    for table_name in table_names:
        if table_name not in present:
            continue
        table = Base.metadata.tables[table_name]
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        for column in table.columns:
            if column.name in columns:
                continue
            target, name = preparer.quote(table_name), preparer.quote(column.name)
            kind = column.type.compile(dialect=connection.dialect)
            connection.execute(text(f"ALTER TABLE {target} ADD COLUMN {name} {kind}"))
            default = column.default
            if default is not None and default.is_scalar:
                connection.execute(
                    table.update().where(column.is_(None)).values({column.name: default.arg})  # type: ignore[attr-defined]
                )
            added.append(f"{table_name}.{column.name}")
    return added


def prepare(connection: Connection) -> None:
    # В той же транзакции и под тем же замком, что и миграции бота.
    loaded = registry.plugins()
    if not loaded:
        return
    connection.execute(text(_LEDGER))
    for plugin in loaded:
        try:
            with connection.begin_nested():
                added = add_missing_columns(connection, plugin.spec.tables)
                if added:
                    logger.info("Plugin %s: columns added: %s", plugin.slug, ", ".join(added))
                applied = {
                    int(version) for (version,) in connection.execute(
                        text("SELECT version FROM plugin_migrations WHERE slug = :slug"), {"slug": plugin.slug})
                }
                for migration in sorted(plugin.spec.migrations, key=lambda item: item.version):
                    if migration.version in applied:
                        continue
                    migration.up(connection)
                    connection.execute(
                        text("INSERT INTO plugin_migrations (slug, version, name) VALUES (:slug, :version, :name)"),
                        {"slug": plugin.slug, "version": migration.version, "name": migration.name},
                    )
        except Exception:
            logger.exception("Plugin %s: tables were not prepared, the plugin is off", plugin.slug)
            registry.disable(plugin.slug, "Не удалось подготовить таблицы плагина.")
