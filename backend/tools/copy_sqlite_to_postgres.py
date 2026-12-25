"""Copy GuardianX rows from the local SQLite file into the configured database.

    cd backend && ../.venv/Scripts/python.exe tools/copy_sqlite_to_postgres.py

Only runs when GUARDIANX_DATABASE_URL points at PostgreSQL. A table that already
holds rows in the target is skipped, so a second run changes nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import create_engine, func, insert, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import IS_SQLITE, engine  # noqa: E402
from app.models import Base  # noqa: E402

SOURCE = Path(__file__).resolve().parent.parent / "data" / "guardianx.db"


def main() -> int:
    if IS_SQLITE:
        print("GUARDIANX_DATABASE_URL is not set: the app already uses this SQLite file.")
        return 1
    if not SOURCE.exists():
        print(f"No source file at {SOURCE}")
        return 1

    source = create_engine("sqlite:///" + SOURCE.as_posix(), future=True)
    copied = 0
    with source.connect() as src, engine.begin() as dst:
        for table in Base.metadata.sorted_tables:
            rows = [dict(row) for row in src.execute(select(table)).mappings().all()]
            if not rows:
                continue
            present = dst.execute(select(func.count()).select_from(table)).scalar() or 0
            if present:
                print(f"skip  {table.name}: target already has {present} row(s)")
                continue
            dst.execute(insert(table), rows)
            copied += len(rows)
            print(f"copy  {table.name}: {len(rows)} row(s)")
    print(f"Done. {copied} row(s) copied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
