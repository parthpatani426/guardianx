"""Defaults, payload builders and consent gates shared by the API and the seed script."""
from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import (
    AppCatalog,
    Consent,
    Device,
    Location,
    MediaSession,
    Policy,
    PolicyAck,
    UsageDaily,
)
from ..timeutil import iso, local_date, utcnow
from .policy import default_config, is_placeholder

POLICY_TYPES = ("screen_time", "notifications", "location", "files")
CONSENT_CATEGORIES = (
    "location",
    "usage",
    "notifications",
    "files",
    "screen",
    "camera",
    "microphone",
    "device_health",
)


def ensure_defaults(db: Session, device: Device) -> None:
    # Retire the sample limits from the first builds: they were never a real report.
    for row in db.query(Policy).filter(
        Policy.device_id == device.id, Policy.policy_type == "screen_time"
    ):
        if is_placeholder(row.config_json):
            row.config_json = default_config("screen_time")
            row.version = (row.version or 1) + 1
            row.updated_at = utcnow()
    existing = {p.policy_type for p in db.query(Policy).filter(Policy.device_id == device.id)}
    for policy_type in POLICY_TYPES:
        if policy_type not in existing:
            db.add(
                Policy(
                    device_id=device.id,
                    policy_type=policy_type,
                    config_json=default_config(policy_type),
                    version=1,
                )
            )
    granted = {c.data_category for c in db.query(Consent).filter(Consent.device_id == device.id)}
    for category in CONSENT_CATEGORIES:
        if category not in granted:
            db.add(
                Consent(
                    device_id=device.id,
                    data_category=category,
                    granted=category == "device_health",
                    granted_at=utcnow() if category == "device_health" else None,
                )
            )
    db.flush()


def retire_placeholder_policies(db: Session) -> int:
    """Start-up repair: drop the sample screen-time limits the first builds created.

    Only the exact sample config is replaced, so a policy a parent edited is kept.
    """
    changed = 0
    for row in db.query(Policy).filter(Policy.policy_type == "screen_time"):
        if is_placeholder(row.config_json):
            row.config_json = default_config("screen_time")
            row.version = (row.version or 1) + 1
            row.updated_at = utcnow()
            changed += 1
    if changed:
        db.commit()
    return changed


def consent_map(db: Session, device: Device) -> dict[str, bool]:
    rows = db.query(Consent).filter(Consent.device_id == device.id).all()
    return {row.data_category: bool(row.granted) for row in rows}


def require_consent(db: Session, device: Device, category: str) -> None:
    row = (
        db.query(Consent)
        .filter(Consent.device_id == device.id, Consent.data_category == category)
        .one_or_none()
    )
    if row is None or not row.granted:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"{category} sharing is switched off on this device",
        )


def latest_location(db: Session, device_id: str) -> Location | None:
    return (
        db.query(Location)
        .filter(Location.device_id == device_id)
        .order_by(Location.captured_at.desc())
        .first()
    )


def policy_payload(db: Session, policy: Policy) -> dict:
    ack = (
        db.query(PolicyAck)
        .filter(PolicyAck.policy_id == policy.id)
        .order_by(PolicyAck.ack_at.desc())
        .first()
    )
    return {
        "id": policy.id,
        "device_id": policy.device_id,
        "policy_type": policy.policy_type,
        "config": policy.config_json or {},
        "version": policy.version,
        "updated_at": iso(policy.updated_at),
        "acknowledged_version": ack.applied_version if ack else None,
        "acknowledged_at": iso(ack.ack_at) if ack else None,
        "ack_status": ack.status if ack else None,
    }


def session_payload(session: MediaSession, device: Device | None = None) -> dict:
    data = {
        "id": session.id,
        "device_id": session.device_id,
        "type": session.type,
        "status": session.status,
        "purpose": session.purpose,
        "max_duration_s": session.max_duration_s,
        "requested_at": iso(session.requested_at),
        "approval_expires_at": iso(session.approval_expires_at),
        "approved_at": iso(session.approved_at),
        "started_at": iso(session.started_at),
        "ended_at": iso(session.ended_at),
        "denial_reason": session.denial_reason,
        "auto_approved": bool(session.auto_approved),
        "grant_id": session.grant_id,
        "standing_access": bool(session.auto_approved),
        "visible_on_device": True,
    }
    if device is not None:
        data["device_label"] = device.label
    return data


def device_snapshot(db: Session, device: Device, include_usage: bool = True) -> dict:
    from ..deps import device_payload  # local import keeps module import order simple

    payload = device_payload(device)
    point = latest_location(db, device.id)
    payload["latest_location"] = (
        {
            "lat": point.latitude,
            "lon": point.longitude,
            "accuracy_m": point.accuracy_m,
            "captured_at": iso(point.captured_at),
            "quality": point.quality,
        }
        if point
        else None
    )
    day = local_date(utcnow(), device.timezone).isoformat()
    seconds = (
        db.query(func.sum(UsageDaily.usage_seconds))
        .filter(UsageDaily.device_id == device.id, UsageDaily.local_date == day)
        .scalar()
        if include_usage
        else 0
    )
    payload["today_seconds"] = int(seconds or 0)
    payload["app_count"] = (
        db.query(func.count(AppCatalog.id)).filter(AppCatalog.device_id == device.id).scalar() or 0
    )
    consents = consent_map(db, device)
    payload["consents"] = consents
    payload["consent_health"] = {
        "granted": sum(1 for value in consents.values() if value),
        "total": len(consents),
    }
    from ..media_grants import grants_view  # local import avoids a cycle at boot

    payload["media_grants"] = grants_view(db, device)
    payload["pending_sessions"] = (
        db.query(func.count(MediaSession.id))
        .filter(
            MediaSession.device_id == device.id,
            MediaSession.status.in_(["WAITING_FOR_DEVICE", "ACTIVE"]),
        )
        .scalar()
        or 0
    )
    # Same window as the live board, so "Active" and "connected" never disagree.
    from ..config import settings

    payload["online"] = bool(
        device.last_seen_at
        and (utcnow() - device.last_seen_at).total_seconds() < settings.presence_seconds
    )
    return payload
