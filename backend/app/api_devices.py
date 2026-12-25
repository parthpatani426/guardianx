"""Enrollment, device registry and revocation (spec 8.1)."""
from __future__ import annotations

import socket
from datetime import timedelta
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

try:  # QR pictures for the pairing screen; pinned in requirements.txt
    import segno
except ImportError:  # pragma: no cover - only when requirements are not installed
    segno = None

from .config import settings
from .db import get_db
from .deps import (
    active_link,
    audit,
    current_user,
    enforce_rate_limit,
    family_device,
    membership,
)
from .events import hub, notify_device
from .models import (
    Device,
    DeviceLink,
    DeviceToken,
    EnrollmentToken,
    Family,
    User,
)
from .schemas import EnrollmentDecision, EnrollmentRequest
from .security import (
    generate_enrollment_code,
    hash_token,
    new_secret,
    normalise_code,
)
from .services.provisioning import device_snapshot, ensure_defaults
from .timeutil import iso, utcnow

router = APIRouter(prefix="/v1")

_LAN_HOST: str | None = None


def _lan_host() -> str:
    """This computer's address on the local network, or an empty string."""
    global _LAN_HOST
    if _LAN_HOST is None:
        _LAN_HOST = ""
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(("8.8.8.8", 53))
                _LAN_HOST = probe.getsockname()[0]
            finally:
                probe.close()
        except OSError:
            _LAN_HOST = ""
    return _LAN_HOST


def connect_origin(request: Request) -> str:
    """Where a phone should open the Companion.

    A link that says `127.0.0.1` works only on this computer, so a local address is
    swapped for the machine's LAN address. Set GUARDIANX_PUBLIC_ORIGIN when the site
    has a real domain (or an HTTPS tunnel).
    """
    if settings.public_origin:
        return settings.public_origin
    base = str(request.base_url).rstrip("/")
    parsed = urlparse(base)
    if parsed.hostname in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        lan = _lan_host()
        if lan:
            port = f":{parsed.port}" if parsed.port else ""
            base = f"{parsed.scheme}://{lan}{port}"
    return base


def qr_data_uri(url: str) -> str | None:
    if segno is None or not url:
        return None
    return segno.make(url, error="m").svg_data_uri(scale=6, border=2)


def pairing_payload(row: EnrollmentToken, request: Request) -> dict:
    """The code plus a link and a QR picture that a phone can scan."""
    code = row.code_hint or ""
    url = f"{connect_origin(request)}/child?code={quote(code)}"
    return {
        "code": code,
        "connect_url": url,
        "qr_svg": qr_data_uri(url),
        "expires_at": iso(row.expires_at),
    }


def _mask_family(name: str) -> str:
    if len(name) <= 2:
        return name + " family"
    return f"The {name[0]}{'*' * (len(name) - 2)}{name[-1]} family"


@router.post("/enrollment-tokens", status_code=status.HTTP_201_CREATED)
def create_enrollment_token(
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    family_id = (payload or {}).get("family_id")
    if not family_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "family_id is required")
    membership(db, user, family_id)
    enforce_rate_limit(request, f"enroll-token:{family_id}", 10, 3600)

    code = generate_enrollment_code()
    row = EnrollmentToken(
        family_id=family_id,
        token_hash=hash_token(normalise_code(code)),
        code_hint=code,
        expires_at=utcnow() + timedelta(minutes=settings.enrollment_ttl_minutes),
        created_by=user.id,
    )
    db.add(row)
    audit(db, family_id, "enrollment.token_created", actor_user_id=user.id, hint=code)
    db.commit()
    return {
        "id": row.id,
        **pairing_payload(row, request),
        "ttl_minutes": settings.enrollment_ttl_minutes,
        "note": "One-time code. The Companion must approve the link before credentials are issued.",
    }


@router.get("/enrollment-tokens/{token_id}")
def pairing_status(
    token_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Lets the pairing screen follow the link while it happens."""
    row = db.get(EnrollmentToken, token_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pairing code not found")
    membership(db, user, row.family_id)
    device = db.get(Device, row.device_id) if row.device_id else None
    if row.used_at is not None:
        state = "linked"
    elif row.rejected_at is not None:
        state = "rejected"
    elif row.expires_at < utcnow():
        state = "expired"
    elif row.device_id is not None:
        state = "phone_joined"
    else:
        state = "waiting"
    return {
        "id": row.id,
        **pairing_payload(row, request),
        "status": state,
        "device": (
            {"id": device.id, "label": device.label, "platform": device.platform}
            if device is not None
            else None
        ),
    }


@router.post("/devices/enroll", status_code=status.HTTP_201_CREATED)
def enroll(payload: EnrollmentRequest, request: Request, db: Session = Depends(get_db)):
    """Step 1: redeem the code, create a pending device awaiting Companion approval."""
    enforce_rate_limit(request, "enroll", 15, 900)
    digest = hash_token(normalise_code(payload.code))
    token = db.query(EnrollmentToken).filter(EnrollmentToken.token_hash == digest).one_or_none()
    if token is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That pairing code is not valid")
    if token.used_at is not None or token.rejected_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That pairing code was already used")
    if token.device_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "That pairing code is already waiting for approval. Ask the parent for a new code.",
        )
    if token.expires_at < utcnow():
        raise HTTPException(status.HTTP_410_GONE, "That pairing code expired. Create a new one.")

    family = db.get(Family, token.family_id)
    device = Device(
        family_id=token.family_id,
        label=payload.label.strip()[:120] or "Child device",
        platform=payload.platform[:40],
        model=payload.model[:120],
        os_version=payload.os_version[:40],
        app_version=payload.app_version[:40],
        timezone=payload.timezone[:64],
        status="pending",
    )
    db.add(device)
    db.flush()
    link = DeviceLink(
        family_id=token.family_id,
        device_id=device.id,
        # The phone that redeems a parent's code is always the child side of the link.
        relationship_label=payload.relationship_label.strip()[:80] or "Child device",
        status="pending",
    )
    db.add(link)
    token.device_id = device.id
    token.approval_expires_at = utcnow() + timedelta(minutes=settings.enrollment_ttl_minutes)
    ensure_defaults(db, device)
    audit(
        db,
        token.family_id,
        "enrollment.device_requested",
        device_id=device.id,
        model=device.model,
        os=device.os_version,
    )
    db.commit()
    return {
        "enrollment_id": token.id,
        "device_id": device.id,
        "family_name": _mask_family(family.name) if family else "a family",
        "requested_device": {
            "label": device.label,
            "model": device.model,
            "os_version": device.os_version,
            "platform": device.platform,
        },
        "approval_expires_at": iso(token.approval_expires_at),
        "status": "pending_device_approval",
    }


@router.get("/devices/enroll/{enrollment_id}")
def enrollment_review(enrollment_id: str, db: Session = Depends(get_db)):
    """Step 2: the Companion shows what it is about to join before approving."""
    token = db.get(EnrollmentToken, enrollment_id)
    if token is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Enrollment not found")
    device = db.get(Device, token.device_id) if token.device_id else None
    family = db.get(Family, token.family_id)
    expired = token.approval_expires_at is not None and token.approval_expires_at < utcnow()
    return {
        "enrollment_id": token.id,
        "family_name": _mask_family(family.name) if family else "a family",
        "device": {
            "id": device.id if device else None,
            "label": device.label if device else "",
            "model": device.model if device else "",
            "os_version": device.os_version if device else "",
        },
        "approval_expires_at": iso(token.approval_expires_at),
        "expired": bool(expired or token.used_at or token.rejected_at),
        "status": (
            "used"
            if token.used_at
            else "rejected"
            if token.rejected_at
            else "expired"
            if expired
            else "pending"
        ),
    }


@router.post("/devices/enroll/{enrollment_id}/decision")
def enrollment_decision(
    enrollment_id: str,
    payload: EnrollmentDecision,
    request: Request,
    db: Session = Depends(get_db),
):
    """Step 3: device-side approval issues the device-scoped credential exactly once."""
    enforce_rate_limit(request, f"enroll-decision:{enrollment_id}", 20, 900)
    token = db.get(EnrollmentToken, enrollment_id)
    if token is None or token.device_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Enrollment not found")
    device = db.get(Device, token.device_id)
    if token.used_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Enrollment already completed")
    if token.rejected_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Enrollment was rejected")
    if token.approval_expires_at and token.approval_expires_at < utcnow():
        raise HTTPException(status.HTTP_410_GONE, "Enrollment request expired")

    if payload.decision == "reject":
        token.rejected_at = utcnow()
        device.status = "revoked"
        device.revoked_at = utcnow()
        link = active_link(db, device.id)
        if link:
            link.status = "revoked"
            link.revoked_at = utcnow()
        audit(db, token.family_id, "enrollment.rejected", device_id=device.id)
        db.commit()
        return {"status": "rejected"}

    raw_token = new_secret(24)
    db.add(DeviceToken(device_id=device.id, token_hash=hash_token(raw_token)))
    token.used_at = utcnow()
    device.status = "active"
    device.last_seen_at = utcnow()
    link = (
        db.query(DeviceLink)
        .filter(DeviceLink.device_id == device.id, DeviceLink.status == "pending")
        .one_or_none()
    )
    if link is None:
        link = DeviceLink(family_id=token.family_id, device_id=device.id)
        db.add(link)
    link.status = "active"
    link.linked_at = utcnow()
    audit(db, token.family_id, "enrollment.approved", device_id=device.id)
    db.commit()
    hub.publish(token.family_id, {"type": "device_linked", "device_id": device.id})
    return {
        "status": "active",
        "device_id": device.id,
        "device_token": raw_token,
        "token_type": "device",
        "warning": "Store this device token in the Companion's encrypted keystore; it is shown once.",
    }


@router.get("/devices")
def list_devices(db: Session = Depends(get_db), user: User = Depends(current_user)):
    from .models import FamilyMember

    family_ids = [
        row.family_id
        for row in db.query(FamilyMember).filter(FamilyMember.user_id == user.id).all()
    ]
    if not family_ids:
        return {"devices": []}
    devices = (
        db.query(Device)
        .filter(Device.family_id.in_(family_ids))
        .order_by(Device.created_at.asc())
        .all()
    )
    return {"devices": [device_snapshot(db, device) for device in devices]}


@router.get("/devices/{device_id}")
def get_device(
    device_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    device = family_device(db, user, device_id)
    payload = device_snapshot(db, device)
    link = active_link(db, device.id)
    payload["relationship_label"] = link.relationship_label if link else None
    payload["linked_at"] = iso(link.linked_at) if link else None
    return payload


@router.delete("/devices/{device_id}/link")
def revoke_device(
    device_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    device = family_device(db, user, device_id)
    now = utcnow()
    device.status = "revoked"
    device.revoked_at = now
    for link in db.query(DeviceLink).filter(DeviceLink.device_id == device.id).all():
        link.status = "revoked"
        link.revoked_at = now
    for token in db.query(DeviceToken).filter(DeviceToken.device_id == device.id).all():
        token.revoked_at = now
    audit(db, device.family_id, "device.revoked", actor_user_id=user.id, device_id=device.id)
    db.commit()
    hub.publish(device.family_id, {"type": "device_revoked", "device_id": device.id})
    notify_device(device.id, {"type": "revoked", "device_id": device.id})
    return {"ok": True, "device_id": device.id, "revoked_at": iso(now)}

