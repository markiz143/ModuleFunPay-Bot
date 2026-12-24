from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from database.models import Base  # noqa: E402
from plugin_platform import registry  # noqa: E402

registry.plugins()
SQLITE_PATH = ROOT / "salut_bot.db"


def live_tables(conn: sqlite3.Connection) -> dict[str, set[str]]:
    cur = conn.cursor()
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    tables = [r[0] for r in cur.fetchall()]
    result: dict[str, set[str]] = {}
    for t in tables:
        cur.execute(f'PRAGMA table_info("{t}")')
        result[t] = {row[1] for row in cur.fetchall()}
    return result


def model_tables() -> dict[str, set[str]]:
    return {
        name: {c.name for c in table.columns}
        for name, table in Base.metadata.tables.items()
    }


def main() -> int:
    conn = sqlite3.connect(str(SQLITE_PATH))
    try:
        live = live_tables(conn)
    finally:
        conn.close()
    models = model_tables()

    live_only_tables = sorted(set(live) - set(models))
    model_only_tables = sorted(set(models) - set(live))

    print(f"Live tables : {len(live)}")
    print(f"Model tables: {len(models)}")
    print()

    if live_only_tables:
        print("TABLES IN LIVE SQLITE BUT NOT IN MODELS:")
        for t in live_only_tables:
            print(f"  - {t}")
        print()
    if model_only_tables:
        print("TABLES IN MODELS BUT NOT IN LIVE SQLITE:")
        for t in model_only_tables:
            print(f"  - {t}")
        print()

    mismatches = 0
    for t in sorted(set(live) & set(models)):
        live_cols = live[t]
        model_cols = models[t]
        missing_in_model = live_cols - model_cols
        missing_in_live = model_cols - live_cols
        if missing_in_model or missing_in_live:
            mismatches += 1
            print(f"TABLE {t}:")
            if missing_in_model:
                print(f"  live has (model missing): {sorted(missing_in_model)}")
            if missing_in_live:
                print(f"  model has (live missing): {sorted(missing_in_live)}")

    print()
    print(f"Tables with column mismatches: {mismatches}")
    return 0 if mismatches == 0 and not live_only_tables else 1


if __name__ == "__main__":
    raise SystemExit(main())
