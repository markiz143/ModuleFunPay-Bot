from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, text

from database import migrations
from database import session as database_session


class _AsyncBeginContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _FakeEngine:
    def __init__(self, connection):
        self.connection = connection

    def begin(self):
        return _AsyncBeginContext(self.connection)


@pytest.mark.asyncio
async def test_init_db_takes_postgres_lock_before_schema_changes(
    monkeypatch,
):
    events = []

    class _Connection:
        dialect = SimpleNamespace(name="postgresql")

        async def execute(self, statement):
            events.append(("execute", str(statement)))

        async def run_sync(self, callable_):
            events.append(
                (
                    "run_sync",
                    getattr(callable_, "__name__", "<lambda>"),
                )
            )

    connection = _Connection()
    monkeypatch.setattr(
        database_session,
        "engine",
        _FakeEngine(connection),
    )

    await database_session.init_db()

    assert events[0] == (
        "execute",
        "SELECT pg_advisory_xact_lock(2140713026)",
    )
    assert events[1] == (
        "execute",
        "SET LOCAL lock_timeout = '60s'",
    )
    first_schema_change = next(
        index
        for index, event in enumerate(events)
        if event[0] == "run_sync"
    )
    assert first_schema_change > 1


def test_settings_migrations_are_registered_once_in_order():
    versions = [migration.version for migration in migrations.MIGRATIONS]

    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))
    assert versions == list(range(migrations.BASELINE + 1, versions[-1] + 1))
