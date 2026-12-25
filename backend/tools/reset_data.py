"""Delete every GuardianX row from the configured database and keep the schema.

    cd backend && ../.venv/Scripts/python.exe tools/reset_data.py --yes

Use it before handing a fresh installation to a real family, or to start from zero.
It keeps the tables, the indexes and the storage layout, and removes every row so the
first real account can register. Works on SQLite and on PostgreSQL (including Supabase).

Stop the app first. A running app that is serving requests holds table locks, and
PostgreSQL then refuses the truncate with a deadlock instead of waiting.
"""
from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import inspect, text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import engine  # noqa: E402
from app.models import Base  # noqa: E402


def row_counts(connection, tables: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in tables:
        counts[name] = int(connection.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar() or 0)
    return counts


def main() -> int:
    if "--yes" not in sys.argv:
        print("This deletes every row in the GuardianX database.")
        print("Run again with --yes to confirm.")
        return 2

    order = [table.name for table in reversed(Base.metadata.sorted_tables)]
    with engine.begin() as connection:
        existing = set(inspect(connection).get_table_names())
        tables = [name for name in order if name in existing]
        missing = [name for name in order if name not in existing]
        before = row_counts(connection, tables)
        total = sum(before.values())
        print(f"Database: {engine.url.render_as_string(hide_password=True)}")
        print(f"{len(tables)} table(s), {total} row(s) to remove.")
        for name in tables:
            if before[name]:
                print(f"  {name}: {before[name]}")
        if total == 0:
            print("Nothing to delete. The database is already empty.")
            return 0

        if engine.dialect.name == "postgresql":
            quoted = ", ".join(f'"{name}"' for name in tables)
            connection.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
        else:
            # Reversed dependency order keeps foreign keys satisfied without switching them off.
            for name in tables:
                connection.execute(text(f'DELETE FROM "{name}"'))

        after = row_counts(connection, tables)
        left = sum(after.values())
        if left:
            print(f"Stopped: {left} row(s) remain.")
            return 1
    if missing:
        print(f"Note: {len(missing)} table(s) are not created yet (they will be on next start).")
    print(f"Done. {total} row(s) removed from {len(tables)} table(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
