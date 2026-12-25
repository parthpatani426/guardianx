"""Shared dependencies: authentication, object-level authorization, auditing, rate limits."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from .db import get_db
from .models import (
    AuditEvent,
    Device,
    DeviceLink,
    DeviceToken,
    FamilyMember,
    MediaSession,
    User,
)
from .security import decode_token, hash_token
from .timeutil import iso, utcnow


def bearer(authorization: str | None = Header(default=None)) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def current_user(
    token: str | None = Depends(bearer), db: Session = Depends(get_db)
) -> User:
    payload = decode_token(token or "")
    if not payload or payload.get("k") != "user":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required")
    user = db.get(User, payload["sub"])
    if user is None or user.disabled_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session is no longer valid")
    return user


def resolve_device(db: Session, token: str | None) -> Device:
    """Turn a raw device token into its device, and mark it as just seen.

    Shared by the HTTP dependency and the device websocket, so both use one rule.
    """
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Device credentials required")
    record = (
        db.query(DeviceToken)
        .filter(DeviceToken.token_hash == hash_token(token), DeviceToken.revoked_at.is_(None))
        .one_or_none()
    )
    if record is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown device credentials")
    device = db.get(Device, record.device_id)
    if device is None or device.revoked_at is not None or device.status != "active":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This device link was revoked")
    record.last_used_at = utcnow()
    device.last_seen_at = utcnow()
    db.commit()
    return device


def current_device(
    token: str | None = Depends(bearer), db: Session = Depends(get_db)
) -> Device:
    return resolve_device(db, token)


@dataclass
class Actor:
    kind: str  # "user" | "device"
    user: User | None = None
    device: Device | None = None


def optional_actor(
    token: str | None = Depends(bearer), db: Session = Depends(get_db)
) -> Actor:
    payload = decode_token(token or "")
    if payload and payload.get("k") == "user":
        user = db.get(User, payload["sub"])
        if user and user.disabled_at is None:
            return Actor("user", user=user)
    if token:
        record = (
            db.query(DeviceToken)
            .filter(DeviceToken.token_hash == hash_token(token), DeviceToken.revoked_at.is_(None))
            .one_or_none()
        )
        if record:
            device = db.get(Device, record.device_id)
            if device and device.revoked_at is None and device.status == "active":
                return Actor("device", device=device)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")


def membership(db: Session, user: User, family_id: str) -> FamilyMember:
    member = (
        db.query(FamilyMember)
        .filter(FamilyMember.family_id == family_id, FamilyMember.user_id == user.id)
        .one_or_none()
    )
    if member is None:
        # 404 (not 403) so a stranger cannot probe for family existence
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Family not found")
    return member


def family_device(db: Session, user: User, device_id: str) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    membership(db, user, device.family_id)
    if device.revoked_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Device link was revoked")
    return device


def audit(
    db: Session,
    family_id: str,
    action: str,
    actor_user_id: str | None = None,
    device_id: str | None = None,
    result: str = "ok",
    **metadata,
) -> AuditEvent:
    event = AuditEvent(
        family_id=family_id,
        actor_user_id=actor_user_id,
        device_id=device_id,
        action=action,
        result=result,
        metadata_json=metadata or {},
    )
    db.add(event)
    return event


def device_payload(device: Device) -> dict:
    return {
        "id": device.id,
        "label": device.label,
        "platform": device.platform,
        "model": device.model,
        "os_version": device.os_version,
        "app_version": device.app_version,
        "timezone": device.timezone,
        "status": device.status,
        "last_seen_at": iso(device.last_seen_at),
        "created_at": iso(device.created_at),
        "revoked_at": iso(device.revoked_at),
        "battery_pct": device.battery_pct,
        "charging": device.charging,
        "storage_free_mb": device.storage_free_mb,
        "storage_total_mb": device.storage_total_mb,
        "connectivity": device.connectivity,
        "health_at": iso(device.health_at),
    }


def active_link(db: Session, device_id: str) -> DeviceLink | None:
    return (
        db.query(DeviceLink)
        .filter(DeviceLink.device_id == device_id, DeviceLink.status == "active")
        .one_or_none()
    )


def expire_sessions(db: Session) -> None:
    """Expire unanswered requests and overrun active sessions (spec 8.8)."""
    now = utcnow()
    stale = (
        db.query(MediaSession)
        .filter(
            MediaSession.status == "WAITING_FOR_DEVICE",
            MediaSession.approval_expires_at.is_not(None),
        )
        .all()
    )
    changed = False
    ended: list[str] = []
    for session in stale:
        if session.approval_expires_at and session.approval_expires_at < now:
            session.status = "EXPIRED"
            session.ended_at = now
            ended.append(session.id)
            changed = True
    active = db.query(MediaSession).filter(MediaSession.status == "ACTIVE").all()
    for session in active:
        if (
            session.started_at
            and (now - session.started_at).total_seconds() > session.max_duration_s
        ):
            session.status = "EXPIRED"
            session.ended_at = now
            ended.append(session.id)
            changed = True
    if changed:
        db.commit()
        from .media import signal_hub

        for session_id in ended:
            signal_hub.close_session_threadsafe(session_id, "expired")


class RateLimiter:
    """Small in-process limiter for login / enrollment / session requests."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.time()
        bucket = self._hits[key]
        while bucket and now - bucket[0] > window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True


limiter = RateLimiter()


def enforce_rate_limit(request: Request, key: str, limit: int, window_seconds: int) -> None:
    client = request.client.host if request.client else "unknown"
    if not limiter.check(f"{key}:{client}", limit, window_seconds):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again shortly."
        )
