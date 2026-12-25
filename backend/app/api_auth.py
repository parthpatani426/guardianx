"""Identity and family routes (spec endpoints /v1/auth/*, /v1/families*)."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from . import google_auth, otp_auth
from .config import settings
from .db import get_db
from .deps import audit, current_user, enforce_rate_limit, family_device, membership
from .models import Family, FamilyMember, User
from .schemas import (
    AccountUpdate,
    FamilyCreate,
    GoogleExchange,
    LoginRequest,
    OtpRequest,
    OtpVerify,
    PasswordResetConfirm,
    PasswordResetRequest,
    RegisterCodeRequest,
    RegisterConfirmRequest,
    RegisterRequest,
)
from .security import create_token, hash_password, verify_password
from .services.provisioning import device_snapshot
from .timeutil import iso

router = APIRouter(prefix="/v1")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


def user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "created_at": iso(user.created_at),
        "auth_provider": user.auth_provider or "password",
        "google_linked": bool(user.google_sub),
        "email_verified": user.email_verified_at is not None,
    }


def families_for(db: Session, user: User) -> list[dict]:
    rows = (
        db.query(Family, FamilyMember)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .filter(FamilyMember.user_id == user.id)
        .all()
    )
    return [
        {
            "id": family.id,
            "name": family.name,
            "role": member.role,
            "owner_user_id": family.owner_user_id,
            "created_at": iso(family.created_at),
        }
        for family, member in rows
    ]


def _session_payload(user: User, db: Session) -> dict:
    return {
        "token": create_token(user.id, "user", settings.token_ttl_minutes * 60),
        "token_type": "bearer",
        "expires_in": settings.token_ttl_minutes * 60,
        "user": user_payload(user),
        "families": families_for(db, user),
    }


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    enforce_rate_limit(request, "register", 10, 3600)
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled on this server")
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a valid email address")
    if db.query(User).filter(User.email == email).one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "That email already has an account")
    try:
        password_hash = hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    user = User(
        email=email,
        display_name=(payload.display_name or email.split("@")[0]).strip()[:120],
        password_hash=password_hash,
    )
    db.add(user)
    db.flush()
    family = Family(
        name=(payload.family_name or "My family").strip()[:120], owner_user_id=user.id
    )
    db.add(family)
    db.flush()
    db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))
    audit(db, family.id, "auth.register", actor_user_id=user.id)
    db.commit()
    return _session_payload(user, db)


@router.post("/auth/register/code")
def register_code(payload: RegisterCodeRequest, request: Request, db: Session = Depends(get_db)):
    """Email a 6-digit code to a new address. An address with an account is refused."""
    enforce_rate_limit(request, "register_code", 12, 900)
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled on this server")
    return otp_auth.request_register_code(db, payload.email)


@router.post("/auth/register/confirm", status_code=status.HTTP_201_CREATED)
def register_confirm(
    payload: RegisterConfirmRequest, request: Request, db: Session = Depends(get_db)
):
    """Create the account after the emailed code is checked. The address is verified."""
    enforce_rate_limit(request, "register_confirm", 30, 900)
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled on this server")
    user = otp_auth.register_with_code(
        db,
        payload.email,
        payload.code,
        payload.password,
        display_name=payload.display_name,
        family_name=payload.family_name,
    )
    return _session_payload(user, db)


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    enforce_rate_limit(request, "login", 20, 900)
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).one_or_none()
    if user is None or user.disabled_at is not None or not verify_password(
        payload.password, user.password_hash
    ):
        # One generic message for every failure, including accounts that only ever used
        # Google: it helps the real owner without confirming whether an account exists.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Email or password is incorrect. If you created this account with Google, use Continue with Google.",
        )
    families = families_for(db, user)
    if families:
        audit(db, families[0]["id"], "auth.login", actor_user_id=user.id)
    db.commit()
    return _session_payload(user, db)


# ---------------------------------------------------------------- Google Sign-In


@router.get("/auth/google/start")
def google_start(
    request: Request,
    mode: str = Query(default="login"),
    db: Session = Depends(get_db),
):
    """Send the browser to Google. `mode=register` is recorded for the audit trail."""
    enforce_rate_limit(request, "google_start", 40, 600)
    if not google_auth.enabled():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google sign-in is not configured on this server. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        )
    return RedirectResponse(google_auth.start(db, request, mode), status_code=status.HTTP_302_FOUND)


@router.get("/auth/google/callback")
def google_callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    db: Session = Depends(get_db),
):
    """Validate the state, exchange the code, then hand the SPA a one-time code."""
    if not google_auth.enabled():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in is not configured")
    target = google_auth.finish(db, request, code=code, state=state, error=error)
    return RedirectResponse(target, status_code=status.HTTP_302_FOUND)


@router.post("/auth/google/exchange")
def google_exchange(
    payload: GoogleExchange, request: Request, db: Session = Depends(get_db)
):
    """Turn the one-time redirect code into the same session payload as a login."""
    enforce_rate_limit(request, "google_exchange", 40, 600)
    user = google_auth.redeem(db, payload.code)
    return _session_payload(user, db)


# ------------------------------------------------------- email sign-in codes


@router.post("/auth/otp/request")
def otp_request(payload: OtpRequest, request: Request, db: Session = Depends(get_db)):
    """Email a 6-digit sign-in code. Works for existing and brand-new addresses."""
    enforce_rate_limit(request, "otp_request", 12, 900)
    return otp_auth.request_code(db, payload.email, payload.purpose)


@router.post("/auth/otp/verify")
def otp_verify(payload: OtpVerify, request: Request, db: Session = Depends(get_db)):
    """Sign in with the emailed code; a new address becomes a new account + family."""
    enforce_rate_limit(request, "otp_verify", 30, 900)
    user = otp_auth.verify_code(db, payload.email, payload.code)
    return _session_payload(user, db)


@router.post("/auth/password/reset")
def password_reset_request(
    payload: PasswordResetRequest, request: Request, db: Session = Depends(get_db)
):
    """Email a reset code. The answer is the same whether or not the account exists."""
    enforce_rate_limit(request, "password_reset", 8, 900)
    return otp_auth.request_reset_code(db, payload.email)


@router.post("/auth/password/reset/confirm")
def password_reset_confirm(
    payload: PasswordResetConfirm, request: Request, db: Session = Depends(get_db)
):
    """Set the new password with the emailed code, then sign the user in."""
    enforce_rate_limit(request, "password_reset_confirm", 20, 900)
    user = otp_auth.reset_password(db, payload.email, payload.code, payload.password)
    return _session_payload(user, db)


@router.get("/auth/me")
def me(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"user": user_payload(user), "families": families_for(db, user)}


@router.patch("/auth/me")
def update_me(
    payload: AccountUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Change the sign-in email or the display name. The current password is required,
    so a stolen session token cannot lock the owner out of the account."""
    enforce_rate_limit(request, "account_update", 10, 900)
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Current password is incorrect")

    changed: list[str] = []
    if payload.display_name is not None:
        name = payload.display_name.strip()
        if not name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a display name")
        user.display_name = name[:120]
        changed.append("display_name")
    if payload.email is not None:
        email = payload.email.strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a valid email address"
            )
        if email != user.email:
            if db.query(User).filter(User.email == email).one_or_none():
                raise HTTPException(status.HTTP_409_CONFLICT, "That email already has an account")
            user.email = email
            # The owner typed the new address; it has not been proven by a mail round trip.
            user.email_verified_at = None
            changed.append("email")

    if changed:
        families = families_for(db, user)
        audit(
            db,
            families[0]["id"] if families else None,
            "auth.profile_updated",
            actor_user_id=user.id,
            fields=changed,
        )
        db.commit()
    return {"user": user_payload(user), "families": families_for(db, user)}


@router.post("/auth/logout")
def logout(db: Session = Depends(get_db), user: User = Depends(current_user)):
    families = families_for(db, user)
    if families:
        audit(db, families[0]["id"], "auth.logout", actor_user_id=user.id)
    db.commit()
    return {"ok": True}


@router.post("/families", status_code=status.HTTP_201_CREATED)
def create_family(
    payload: FamilyCreate, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    family = Family(name=payload.name.strip(), owner_user_id=user.id)
    db.add(family)
    db.flush()
    db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))
    audit(db, family.id, "family.created", actor_user_id=user.id)
    db.commit()
    return {"id": family.id, "name": family.name, "role": "owner"}


@router.get("/families")
def list_families(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"families": families_for(db, user)}


@router.get("/families/{family_id}")
def family_detail(
    family_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    membership(db, user, family_id)
    family = db.get(Family, family_id)
    members = (
        db.query(FamilyMember, User)
        .join(User, User.id == FamilyMember.user_id)
        .filter(FamilyMember.family_id == family_id)
        .all()
    )
    return {
        "id": family.id,
        "name": family.name,
        "created_at": iso(family.created_at),
        "members": [
            {
                "user_id": member.user_id,
                "display_name": account.display_name,
                "email": account.email,
                "role": member.role,
            }
            for member, account in members
        ],
    }


@router.get("/families/{family_id}/dashboard")
def dashboard(
    family_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    from .models import Device, GeofenceEvent

    membership(db, user, family_id)
    devices = (
        db.query(Device)
        .filter(Device.family_id == family_id, Device.revoked_at.is_(None))
        .order_by(Device.created_at.asc())
        .all()
    )
    device_rows = [device_snapshot(db, device) for device in devices]
    alerts = (
        db.query(GeofenceEvent)
        .filter(GeofenceEvent.device_id.in_([d.id for d in devices] or [""]))
        .order_by(GeofenceEvent.occurred_at.desc())
        .limit(8)
        .all()
    )
    return {
        "family": {"id": family_id, "name": db.get(Family, family_id).name},
        "devices": device_rows,
        "alerts": [
            {
                "id": row.id,
                "device_id": row.device_id,
                "geofence_id": row.geofence_id,
                "type": row.event_type,
                "occurred_at": iso(row.occurred_at),
                "distance_m": row.distance_m,
            }
            for row in alerts
        ],
    }


@router.get("/families/{family_id}/audit")
def family_audit(
    family_id: str,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    from .models import AuditEvent

    membership(db, user, family_id)
    limit = max(1, min(limit, 200))
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.family_id == family_id)
        .order_by(AuditEvent.created_at.desc())
        .offset(max(0, offset))
        .limit(limit)
        .all()
    )
    return {
        "events": [
            {
                "id": row.id,
                "action": row.action,
                "result": row.result,
                "actor_user_id": row.actor_user_id,
                "device_id": row.device_id,
                "created_at": iso(row.created_at),
                "metadata": row.metadata_json or {},
            }
            for row in rows
        ]
    }


@router.get("/devices/{device_id}/audit")
def device_audit(
    device_id: str, limit: int = 50, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    from .models import AuditEvent

    device = family_device(db, user, device_id)
    rows = (
        db.query(AuditEvent)
        .filter(AuditEvent.device_id == device.id)
        .order_by(AuditEvent.created_at.desc())
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return {
        "events": [
            {
                "id": row.id,
                "action": row.action,
                "result": row.result,
                "created_at": iso(row.created_at),
                "metadata": row.metadata_json or {},
            }
            for row in rows
        ]
    }
