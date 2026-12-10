"""Password hashing, signed bearer tokens and one-time enrollment secrets."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from .config import settings

PBKDF2_ITERATIONS = 260_000
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def hash_password(password: str) -> str:
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iters, salt_hex, digest_hex = encoded.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(iters)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _sign(payload: bytes) -> str:
    return _b64e(hmac.new(settings.secret.encode(), payload, hashlib.sha256).digest())


def create_token(subject: str, kind: str, ttl_seconds: int, **extra) -> str:
    body = {"sub": subject, "k": kind, "exp": int(time.time()) + ttl_seconds, **extra}
    payload = _b64e(json.dumps(body, separators=(",", ":")).encode())
    return f"{payload}.{_sign(payload.encode())}"


def decode_token(token: str) -> dict | None:
    if not token or token.count(".") != 1:
        return None
    payload, signature = token.split(".", 1)
    if not hmac.compare_digest(_sign(payload.encode()), signature):
        return None
    try:
        body = json.loads(_b64d(payload))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(body.get("exp", 0)) < int(time.time()):
        return None
    return body


def new_secret(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def hash_otp(code: str) -> str:
    """A six-digit code is tiny, so bind it to the server secret before storing it."""
    return hmac.new(settings.secret.encode(), code.encode(), hashlib.sha256).hexdigest()


def generate_enrollment_code() -> str:
    """One-time pairing code, e.g. GX-7FK2-9QDM-4H2P (60 bits, 15 minute expiry)."""
    block = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(12))
    return f"GX-{block[:4]}-{block[4:8]}-{block[8:]}"


def normalise_code(code: str) -> str:
    cleaned = "".join(c for c in (code or "").upper() if c.isalnum())
    if cleaned.startswith("GX"):
        cleaned = cleaned[2:]
    return cleaned


def redact_title(title: str | None, mode: str = "metadata_only", max_len: int = 60) -> str:
    """Notification bodies are never stored. Only `title_only` keeps a short title."""
    if not title or mode in ("metadata_only", "off", "none"):
        return ""
    text = " ".join(title.split())
    return text[:max_len]
