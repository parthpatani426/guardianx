"""Database engine/session. SQLite by default, PostgreSQL via GUARDIANX_DATABASE_URL."""
import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from .config import BASE_DIR

# Hosts that are reached over a private/local link and need no TLS.
_LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1", "db", "postgres", "host.docker.internal"}


def database_url() -> str:
    url = os.getenv("GUARDIANX_DATABASE_URL", "").strip()
    if url:
        return url
    path = os.getenv("GUARDIANX_DB_PATH", "").strip()
    if not path:
        path = str(Path(BASE_DIR) / "data" / "guardianx.db")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return "sqlite:///" + Path(path).as_posix()


def postgres_url(url: str) -> str:
    """Accept a plain `postgres://` URL (what a hosted dashboard shows) and make it
    usable: pick the psycopg driver and demand TLS for any non-local host, because
    managed providers refuse plaintext connections."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    if (parts.hostname or "").lower() not in _LOCAL_HOSTS and "sslmode" not in query:
        query["sslmode"] = "require"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


URL = database_url()
IS_SQLITE = URL.startswith("sqlite")
if not IS_SQLITE:
    URL = postgres_url(URL)

# SQLite keeps its own single-connection pool; a QueuePool there deadlocks start-up.
POOL_OPTIONS = (
    {}
    if IS_SQLITE
    else {
        # Hosted poolers drop idle connections, so check a pooled connection before
        # use and recycle it well inside the pooler's idle timeout. The pool stays
        # small: the provider's pooler keeps the real server connections open.
        "pool_size": 5,
        "max_overflow": 10,
        "pool_timeout": 15,
    }
)

engine = create_engine(
    URL,
    connect_args=(
        {"check_same_thread": False, "timeout": 20}
        if IS_SQLITE
        # A hosted database must fail fast instead of hanging a request for a minute.
        else {"connect_timeout": 10}
    ),
    pool_pre_ping=True,
    pool_recycle=300,
    **POOL_OPTIONS,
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
