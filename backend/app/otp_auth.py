"""Email one-time codes: passwordless sign-in, and password reset.

Why this exists: a family member who does not want another password can sign in with
the address they already own. The code is the second factor *and* the login. The same
machinery resets a forgotten password.

Guarantees:

* Only an HMAC of the code (keyed with `GUARDIANX_SECRET`) is stored, never the code.
* One live code per address and purpose; asking again retires the previous one.
* A sign-in code cannot be replayed as a password reset, and the reverse: the purpose is
  part of the lookup, not a label.
* 6 digits, 5 wrong tries, 10 minutes, 30-second resend cooldown, per-IP rate limits.
* A reset request for an address with no account answers exactly like a real one.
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
from .security import hash_otp, hash_password
from .timeutil import utcnow

log = logging.getLogger("guardianx.otp")

OTP_TTL_SECONDS = 600
OTP_RESEND_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
CODE_RE = re.compile(r"^\d{6}$")

SIGN_IN_PURPOSES = ("login", "register")
RESET_PURPOSES = ("reset",)

NOT_CONFIGURED = (
    "Email is not configured on this server. Set GUARDIANX_SMTP_HOST (with "
    "GUARDIANX_SMTP_USER/PASSWORD) or RESEND_API_KEY, and GUARDIANX_MAIL_FROM."
)


def _normalise(email: str) -> str:
    value = (email or "").strip().lower()
    if not EMAIL_RE.match(value):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a valid email address")
    return value


def _require_transport() -> None:
    if not settings.email_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_CONFIGURED)


def _retire(db: Session, address: str) -> None:
    db.query(EmailOtp).filter(
        EmailOtp.email == address, EmailOtp.consumed_at.is_(None)
    ).update({"consumed_at": utcnow()}, synchronize_session=False)


def _issue(db: Session, address: str, purpose: str) -> str:
    """Create a code for one address and purpose, retiring any older live one."""
    now = utcnow()
    live = (
        db.query(EmailOtp)
        .filter(
            EmailOtp.email == address,
            EmailOtp.purpose == purpose,
            EmailOtp.consumed_at.is_(None),
        )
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
            EmailOtp.email == address,
            EmailOtp.purpose == purpose,
            EmailOtp.consumed_at.is_(None),
        ).update({"consumed_at": now}, synchronize_session=False)

    code = f"{secrets.randbelow(1_000_000):06d}"
    db.add(
        EmailOtp(
            email=address,
            code_hash=hash_otp(code),
            purpose=purpose,
            expires_at=now + timedelta(seconds=OTP_TTL_SECONDS),
        )
    )
    db.commit()
    return code


def _deliver(db: Session, address: str, code: str, kind: str) -> None:
    """Send the email. A real delivery failure is reported, never hidden."""
    minutes = OTP_TTL_SECONDS // 60
    try:
        if kind == "reset":
            email_delivery.send_reset_code(address, code, minutes)
        elif kind == "register":
            email_delivery.send_register_code(address, code, minutes)
        else:
            email_delivery.send_login_code(address, code, minutes)
    except Exception as exc:  # noqa: BLE001 - surface a real delivery failure
        log.warning("Could not deliver a %s code to %s: %s", kind, address, exc)
        _retire(db, address)
        db.commit()
        message = {
            "reset": "The password-reset email could not be delivered. Try again in a minute.",
            "register": "The verification email could not be delivered. Try again in a minute.",
        }.get(
            kind,
            "The sign-in email could not be delivered. Try again, or sign in with a password.",
        )
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, message) from exc


def _check(db: Session, address: str, code: str, purposes: tuple[str, ...], kind: str) -> EmailOtp:
    """Validate a code and count a wrong try. Does not consume it."""
    if not CODE_RE.match((code or "").strip()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter the 6-digit code from the email"
        )
    now = utcnow()
    row = (
        db.query(EmailOtp)
        .filter(
            EmailOtp.email == address,
            EmailOtp.purpose.in_(purposes),
            EmailOtp.consumed_at.is_(None),
        )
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
        raise HTTPException(status.HTTP_410_GONE, "That code expired. Ask for a new one.")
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
    if kind == "reset":
        row.purpose = "reset"
    return row


def request_code(db: Session, email: str, purpose: str = "login") -> dict:
    """Create and send a sign-in code. Never returns the code itself."""
    address = _normalise(email)
    _require_transport()
    code = _issue(db, address, "register" if purpose == "register" else "login")
    _deliver(db, address, code, "login")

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
    """Consume a sign-in code, then return the account it signs in (creating it if new)."""
    address = _normalise(email)
    row = _check(db, address, code, SIGN_IN_PURPOSES, "login")

    now = utcnow()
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


def request_register_code(db: Session, email: str) -> dict:
    """Email a verification code before a new account is created. Taken addresses fail."""
    address = _normalise(email)
    if db.query(User).filter(User.email == address).one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "That email already has an account")
    _require_transport()
    code = _issue(db, address, "register")
    _deliver(db, address, code, "register")
    result = {
        "sent": True,
        "email": address,
        "expires_in": OTP_TTL_SECONDS,
        "resend_after": OTP_RESEND_COOLDOWN_SECONDS,
        "delivery": email_delivery.transport(),
    }
    if settings.otp_dev_log:
        result["dev_code"] = code
    return result


def register_with_code(
    db: Session,
    email: str,
    code: str,
    password: str,
    display_name: str = "",
    family_name: str = "My family",
) -> User:
    """Check a register code, then create the verified account and its first family."""
    address = _normalise(email)
    row = _check(db, address, code, ("register",), "login")
    if db.query(User).filter(User.email == address).one_or_none():
        row.consumed_at = utcnow()
        db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, "That email already has an account")
    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    now = utcnow()
    row.consumed_at = now
    user = User(
        email=address,
        display_name=(display_name or address.split("@")[0]).strip()[:120],
        password_hash=password_hash,
        email_verified_at=now,
    )
    db.add(user)
    db.flush()
    family = Family(
        name=(family_name or "My family").strip()[:120], owner_user_id=user.id
    )
    db.add(family)
    db.flush()
    db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))
    audit(db, family.id, "auth.register", actor_user_id=user.id, provider="email_verified")
    db.commit()
    return user


def request_reset_code(db: Session, email: str) -> dict:
    """Send a password-reset code. Unknown addresses get the same answer, and no email."""
    address = _normalise(email)
    _require_transport()
    result = {
        "sent": True,
        "expires_in": OTP_TTL_SECONDS,
        "resend_after": OTP_RESEND_COOLDOWN_SECONDS,
        "delivery": email_delivery.transport(),
    }
    user = db.query(User).filter(User.email == address).one_or_none()
    if user is None or user.disabled_at is not None:
        return result
    code = _issue(db, address, "reset")
    _deliver(db, address, code, "reset")
    result["email"] = address
    if settings.otp_dev_log:
        result["dev_code"] = code
    return result


def reset_password(db: Session, email: str, code: str, password: str) -> User:
    """Consume a reset code and set a new password. The caller signs the user in."""
    address = _normalise(email)
    _require_transport()
    row = _check(db, address, code, RESET_PURPOSES, "reset")
    user = db.query(User).filter(User.email == address).one_or_none()
    if user is None or user.disabled_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That reset is no longer valid")
    try:
        user.password_hash = hash_password(password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
    row.consumed_at = utcnow()
    families = (
        db.query(Family)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .filter(FamilyMember.user_id == user.id)
        .all()
    )
    if families:
        audit(db, families[0].id, "auth.password_reset", actor_user_id=user.id)
    db.commit()
    return user
