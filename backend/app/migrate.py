"""Idempotent column top-ups for databases created before a field existed.

`Base.metadata.create_all` adds missing tables but never adds a column to a table
that already exists. An existing installation (including the deployed one) would
therefore fail the moment a new field is queried. This runs at startup, changes
nothing when the schema is current, and is safe to run repeatedly.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

log = logging.getLogger("guardianx.migrate")

# table -> column -> DDL type/default template ({false} becomes the dialect's false)
ADDED_COLUMNS: Mapping[str, Mapping[str, str]] = {
    "media_sessions": {
        "auto_approved": "BOOLEAN NOT NULL DEFAULT {false}",
        "grant_id": "VARCHAR(36)",
    },
    "users": {
        "google_sub": "VARCHAR(64)",
        "email_verified_at": "DATETIME",
        "auth_provider": "VARCHAR(24) NOT NULL DEFAULT 'password'",
    },
}

# Postgres and SQLite both accept this form; NULLs stay distinct in a unique index.
ADDED_INDEXES: Mapping[str, str] = {
    "ux_users_google_sub": "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_google_sub ON users (google_sub)",
}


def apply(engine: Engine) -> list[str]:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    is_sqlite = engine.dialect.name == "sqlite"
    false_literal = "0" if is_sqlite else "false"
    # SQLite has DATETIME, Postgres has TIMESTAMP. The templates above use the former.
    datetime_type = "DATETIME" if is_sqlite else "TIMESTAMP"
    added: list[str] = []
    with engine.begin() as connection:
        for table, columns in ADDED_COLUMNS.items():
            if table not in tables:
                continue
            present = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name in present:
                    continue
                statement = f"ALTER TABLE {table} ADD COLUMN {name} " + ddl.format(
                    false=false_literal
                ).replace("DATETIME", datetime_type)
                connection.execute(text(statement))
                added.append(f"{table}.{name}")
    if added:
        log.info("Applied schema top-ups: %s", ", ".join(added))
    tables = set(inspect(engine).get_table_names())
    with engine.begin() as connection:
        for index, statement in ADDED_INDEXES.items():
            if "users" not in tables:
                break
            connection.execute(text(statement))
    return added
