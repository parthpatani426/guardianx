"""Database engine/session. SQLite by default, PostgreSQL via GUARDIANX_DATABASE_URL."""
import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from .config import BASE_DIR


def database_url() -> str:
    url = os.getenv("GUARDIANX_DATABASE_URL", "").strip()
    if url:
        return url
    path = os.getenv("GUARDIANX_DB_PATH", "").strip()
    if not path:
        path = str(Path(BASE_DIR) / "data" / "guardianx.db")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return "sqlite:///" + Path(path).as_posix()


URL = database_url()
IS_SQLITE = URL.startswith("sqlite")

engine = create_engine(
    URL,
    connect_args={"check_same_thread": False, "timeout": 20} if IS_SQLITE else {},
    pool_pre_ping=not IS_SQLITE,
    future=True,
)

if IS_SQLITE:  # WAL keeps the websocket reader and writers from blocking each other
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
