"""Email one-time-code sign-in ("enter your Gmail, get a 6-digit code").

Why this exists: a family member who does not want another password can sign in with
the address they already own. The code is the second factor *and* the login.

Guarantees:

* Only an HMAC of the code (keyed with `GUARDIANX_SECRET`) is stored, never the code.
* One live code per address; asking again retires the previous one.
* 6 digits, 5 wrong tries, 10 minutes, 30-second resend cooldown, per-IP rate limits.
* The code is never returned by the API on a configured server. `GUARDIANX_OTP_DEV_LOG=1`
  prints it to the server log and returns it in the `dev_code` field for local
  development only; otherwise a real email must go out.
"""
from __future__ import annotations

import hmac
import logging
import re
import secrets
from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from . import email_delivery
from .config import settings
from .deps import audit
from .models import EmailOtp, Family, FamilyMember, User
from .security import hash_otp
from .timeutil import utcnow

log = logging.getLogger("guardianx.otp")

OTP_TTL_SECONDS = 600
OTP_RESEND_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
CODE_RE = re.compile(r"^\d{6}$")


def _normalise(email: str) -> str:
    value = (email or "").strip().lower()
    if not EMAIL_RE.match(value):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a valid email address")
    return value


def request_code(db: Session, email: str, purpose: str = "login") -> dict:
    """Create and send a code. Never returns the code itself."""
    address = _normalise(email)
    if not settings.email_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Email sign-in is not configured on this server. Set GUARDIANX_SMTP_HOST (with "
            "GUARDIANX_SMTP_USER/PASSWORD) or RESEND_API_KEY, and GUARDIANX_MAIL_FROM.",
        )

    now = utcnow()
    live = (
        db.query(EmailOtp)
        .filter(EmailOtp.email == address, EmailOtp.consumed_at.is_(None))
        .order_by(EmailOtp.created_at.desc())
        .first()
    )
    if live is not None:
        waited = (now - live.created_at).total_seconds()
        if waited < OTP_RESEND_COOLDOWN_SECONDS:
            wait = int(OTP_RESEND_COOLDOWN_SECONDS - waited) + 1
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"A code was just sent. Try again in {wait} seconds.",
            )
        db.query(EmailOtp).filter(
            EmailOtp.email == address, EmailOtp.consumed_at.is_(None)
        ).update({"consumed_at": now}, synchronize_session=False)

    code = f"{secrets.randbelow(1_000_000):06d}"
    row = EmailOtp(
        email=address,
        code_hash=hash_otp(code),
        purpose="register" if purpose == "register" else "login",
        expires_at=now + timedelta(seconds=OTP_TTL_SECONDS),
    )
    db.add(row)
    db.commit()

    try:
        email_delivery.send_login_code(address, code, OTP_TTL_SECONDS // 60)
    except Exception as exc:  # noqa: BLE001 - surface a real delivery failure
        log.warning("Could not deliver a sign-in code to %s: %s", address, exc)
        row.consumed_at = utcnow()
        db.commit()
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "The sign-in email could not be delivered. Try again, or sign in with a password.",
        ) from exc

    result = {
        "sent": True,
        "email": address,
        "expires_in": OTP_TTL_SECONDS,
        "resend_after": OTP_RESEND_COOLDOWN_SECONDS,
        "delivery": email_delivery.transport(),
    }
    if settings.otp_dev_log:
        # Local-development escape hatch, and only then: the page shows the same code the
        # log prints, because no mail provider is configured. Remove GUARDIANX_OTP_DEV_LOG
        # and this field disappears from every response.
        result["dev_code"] = code
    return result


def verify_code(db: Session, email: str, code: str) -> User:
    """Consume a code, then return the account it signs in (creating it if new)."""
    address = _normalise(email)
    if not CODE_RE.match((code or "").strip()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter the 6-digit code from the email"
        )
    now = utcnow()
    row = (
        db.query(EmailOtp)
        .filter(EmailOtp.email == address, EmailOtp.consumed_at.is_(None))
        .order_by(EmailOtp.created_at.desc())
        .first()
    )
    if row is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Ask for a new code — this one is no longer valid."
        )
    if row.expires_at < now:
        row.consumed_at = now
        db.commit()
        raise HTTPException(
            status.HTTP_410_GONE, "That code expired. Ask for a new one."
        )
    if row.attempts >= OTP_MAX_ATTEMPTS:
        row.consumed_at = now
        db.commit()
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong codes. Ask for a new one."
        )
    if not hmac.compare_digest(row.code_hash, hash_otp((code or "").strip())):
        row.attempts += 1
        left = max(0, OTP_MAX_ATTEMPTS - row.attempts)
        db.commit()
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"That code is not right. {left} {'try' if left == 1 else 'tries'} left.",
        )

    row.consumed_at = now
    user = db.query(User).filter(User.email == address).one_or_none()
    if user is not None:
        if user.disabled_at is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is disabled")
        if user.email_verified_at is None:
            user.email_verified_at = now
    else:
        if not settings.allow_registration:
            db.commit()
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "No GuardianX account uses that address and registration is closed",
            )
        user = User(
            email=address,
            display_name=address.split("@")[0][:120],
            password_hash="!otp-only",
            auth_provider="otp",
            email_verified_at=now,
        )
        db.add(user)
        db.flush()
        family = Family(name="My family", owner_user_id=user.id)
        db.add(family)
        db.flush()
        db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))
        audit(db, family.id, "auth.register", actor_user_id=user.id, provider="email_otp")

    families = (
        db.query(Family)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .filter(FamilyMember.user_id == user.id)
        .all()
    )
    if families:
        audit(db, families[0].id, "auth.login", actor_user_id=user.id, provider="email_otp")
    db.commit()
    return user
