"""Standing media access ("remember this approval").

A parent used to have to ask, and the phone owner approve, for every single screen or
camera session. That is the wrong default for repeated help, so the phone can now
approve a capability once:

* for a bounded window (hours), or until it is switched off (`hours = 0`);
* capped per session, so a standing grant never turns into an open-ended stream;
* subordinate to the device's own consent switch — revoke the switch and the grant
  stops granting anything immediately;
* revocable at any moment from the phone or from a guardian's console;
* audited on create, use and revoke.

Screen capture keeps one platform requirement: Android itself asks for
MediaProjection consent for each capture session. GuardianX cannot and must not
bypass that system dialog; a standing grant removes the *app-level* re-approval, not
Android's own prompt.
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from .models import Consent, Device, MediaGrant, MediaSession
from .timeutil import iso, utcnow

CAPABILITIES = ("screen", "camera", "microphone")
SESSION_TYPES = {
    "screen": ("screen", "screen_mic"),
    "camera": (
        "camera_front",
        "camera_rear",
        "camera_front_mic",
        "camera_rear_mic",
    ),
    "microphone": (
        "microphone",
        "screen_mic",
        "camera_front_mic",
        "camera_rear_mic",
    ),
}


def capabilities_for(session_type: str) -> list[str]:
    """A combined session needs every capability it uses."""
    caps: list[str] = []
    if session_type.startswith("camera"):
        caps.append("camera")
    elif session_type.startswith("screen"):
        caps.append("screen")
    if session_type == "microphone" or session_type.endswith("_mic"):
        caps.append("microphone")
    return caps
MAX_GRANT_HOURS = 168
MIN_SESSION_SECONDS = 30
MAX_SESSION_SECONDS = 1800
DEFAULT_SESSION_SECONDS = 300


def capability_for(session_type: str) -> str:
    """Map a session type ("camera_rear") onto its capability ("camera")."""
    if session_type.startswith("camera"):
        return "camera"
    if session_type == "microphone":
        return "microphone"
    return "screen"


def is_active(grant: MediaGrant, now=None) -> bool:
    if grant.status != "active":
        return False
    now = now or utcnow()
    return grant.expires_at is None or grant.expires_at > now


def consent_on(db: Session, device: Device, capability: str) -> bool:
    row = (
        db.query(Consent)
        .filter(Consent.device_id == device.id, Consent.data_category == capability)
        .one_or_none()
    )
    return bool(row and row.granted)


def grant_payload(grant: MediaGrant) -> dict:
    now = utcnow()
    return {
        "id": grant.id,
        "device_id": grant.device_id,
        "capability": grant.capability,
        "status": grant.status,
        "active": is_active(grant, now),
        "consent_on": True,
        "max_session_seconds": grant.max_session_seconds,
        "granted_at": iso(grant.granted_at),
        "expires_at": iso(grant.expires_at),
        "until_revoked": grant.expires_at is None,
        "last_used_at": iso(grant.last_used_at),
        "revoked_at": iso(grant.revoked_at),
        "revoked_reason": grant.revoked_reason,
    }


def grants_for(db: Session, device: Device) -> list[MediaGrant]:
    return (
        db.query(MediaGrant)
        .filter(MediaGrant.device_id == device.id)
        .order_by(MediaGrant.capability)
        .all()
    )


def grants_view(db: Session, device: Device) -> list[dict]:
    payloads = []
    for grant in grants_for(db, device):
        payload = grant_payload(grant)
        # A switch that was turned off later must not look like usable access.
        if payload["active"] and not consent_on(db, device, grant.capability):
            payload["active"] = False
            payload["consent_on"] = False
        payloads.append(payload)
    return payloads


def active_grant(db: Session, device: Device, session_type: str) -> MediaGrant | None:
    """The grant that lets this session start now, or None when the phone must approve.

    A camera-with-sound session needs both the camera and the microphone grant, so a
    missing half sends the request to the phone instead of starting silently.
    """
    found: list[MediaGrant] = []
    for capability in capabilities_for(session_type):
        grant = (
            db.query(MediaGrant)
            .filter(MediaGrant.device_id == device.id, MediaGrant.capability == capability)
            .one_or_none()
        )
        if grant is None or not is_active(grant) or not consent_on(db, device, capability):
            return None
        found.append(grant)
    if not found:
        return None
    return min(found, key=lambda grant: grant.max_session_seconds)


def upsert_grant(
    db: Session,
    device: Device,
    capability: str,
    hours: int,
    max_session_seconds: int,
) -> MediaGrant:
    if capability not in CAPABILITIES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown capability")
    if device.revoked_at is not None or device.status != "active":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This device link was revoked")
    if not consent_on(db, device, capability):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"{capability} sharing is switched off on this device",
        )
    hours = max(0, min(int(hours), MAX_GRANT_HOURS))
    seconds = max(MIN_SESSION_SECONDS, min(int(max_session_seconds), MAX_SESSION_SECONDS))
    now = utcnow()
    grant = (
        db.query(MediaGrant)
        .filter(MediaGrant.device_id == device.id, MediaGrant.capability == capability)
        .one_or_none()
    )
    if grant is None:
        grant = MediaGrant(device_id=device.id, capability=capability, granted_at=now)
        db.add(grant)
    grant.status = "active"
    grant.granted_at = now
    grant.updated_at = now
    grant.expires_at = now + timedelta(hours=hours) if hours > 0 else None
    grant.max_session_seconds = seconds
    grant.revoked_at = None
    grant.revoked_reason = ""
    db.flush()
    return grant


def close_sessions_for_capability(db: Session, device: Device, capability: str) -> list[str]:
    """End live sessions that depended on access which is being taken away."""
    types = SESSION_TYPES.get(capability, ())
    if not types:
        return []
    now = utcnow()
    rows = (
        db.query(MediaSession)
        .filter(
            MediaSession.device_id == device.id,
            MediaSession.status == "ACTIVE",
            MediaSession.type.in_(types),
        )
        .all()
    )
    for session in rows:
        session.status = "REVOKED"
        session.ended_at = now
    return [session.id for session in rows]


def revoke_grant(
    db: Session,
    device: Device,
    capability: str,
    reason: str = "",
) -> tuple[MediaGrant, list[str]]:
    if capability not in CAPABILITIES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown capability")
    grant = (
        db.query(MediaGrant)
        .filter(MediaGrant.device_id == device.id, MediaGrant.capability == capability)
        .one_or_none()
    )
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No standing access for that capability")
    now = utcnow()
    grant.status = "revoked"
    grant.revoked_at = now
    grant.revoked_reason = reason[:160]
    grant.updated_at = now
    closed = close_sessions_for_capability(db, device, capability)
    db.flush()
    if closed:
        from .media import signal_hub

        for session_id in closed:
            signal_hub.close_session_threadsafe(session_id, "access revoked")
    return grant, closed
