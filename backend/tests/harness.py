"""Start a throwaway GuardianX server for one test run.

Every suite gets its own process, its own free port and its own empty SQLite file, so a
test can never read, change or depend on the data of a real deployment. Nothing here
touches `backend/data/guardianx.db` or whatever `GUARDIANX_DATABASE_URL` points at.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _healthy(base: str) -> bool:
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=2) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001 - not up yet
        return False


def temp_db() -> Path:
    return Path(os.getenv("TEMP", "/tmp")) / f"gx-test-{uuid.uuid4().hex[:8]}.db"


def start_app(env_extra: dict | None = None) -> tuple[subprocess.Popen, str, Path]:
    """Start the API on a free port with a fresh database. Returns (process, base, db)."""
    port = free_port()
    db_path = temp_db()
    env = {
        **os.environ,
        # Blank wins over backend/.env: a suite must never write to the real database.
        "GUARDIANX_DATABASE_URL": "",
        "GUARDIANX_DB_PATH": str(db_path),
        "GUARDIANX_SECRET": f"test-secret-{uuid.uuid4().hex}",
        "GUARDIANX_ALLOW_REGISTRATION": "1",
        "GUARDIANX_OTP_DEV_LOG": "0",
        **(env_extra or {}),
    }
    process = subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(160):
        if process.poll() is not None:
            raise SystemExit(f"GuardianX test server on {port} exited during start-up")
        if _healthy(base):
            return process, base, db_path
        time.sleep(0.25)
    process.terminate()
    raise SystemExit(f"GuardianX test server on {port} did not start")


def stop_app(process: subprocess.Popen, db_path: Path) -> None:
    try:
        process.terminate()
        process.wait(timeout=20)
    except Exception:  # noqa: BLE001 - already gone
        process.kill()
    # Windows keeps the SQLite handle open for a moment after the process exits, so
    # retry the cleanup instead of failing the run on a locked temp file.
    for _ in range(20):
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.25)
