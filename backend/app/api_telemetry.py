"""Device-facing telemetry, consent and session routes (Companion protocol)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .deps import (
    audit,
    current_device,
    family_device,
    optional_actor,
)
from .events import hub
from .media import signal_hub
from .media_grants import (
    CAPABILITIES,
    grant_payload,
    grants_view,
    revoke_grant,
    upsert_grant,
)
from .models import (
    AppCatalog,
    Consent,
    Device,
    DeviceCommand,
    Family,
    Geofence,
    Location,
    MediaSession,
    Notification,
    Policy,
    PolicyAck,
    UsageOpenSession,
)
from .schemas import (
    AppUpload,
    CommandAck as CommandAckSchema,
    ConsentUpdate,
    Heartbeat,
    LocationUpload,
    MediaDecision,
    MediaGrantCreate,
    NotificationUpload,
    PolicyAck as PolicyAckSchema,
    UsageUpload,
)
from .security import redact_title
from .services import geo, usage
from .services.provisioning import (
    consent_map,
    policy_payload,
    require_consent,
    session_payload,
)
from .timeutil import iso, parse_dt, utcnow

router = APIRouter(prefix="/v1")


def _notify_family(device: Device, message: dict) -> None:
    hub.publish(device.family_id, {"device_id": device.id, **message})


@router.get("/device/me")
def device_me(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    family = db.get(Family, device.family_id)
    policies = db.query(Policy).filter(Policy.device_id == device.id).all()
    return {
        "device": {
            "id": device.id,
            "label": device.label,
            "model": device.model,
            "os_version": device.os_version,
            "timezone": device.timezone,
            "status": device.status,
        },
        "family": {"id": family.id, "name": family.name} if family else None,
        "consents": consent_map(db, device),
        "policies": [policy_payload(db, p) for p in policies],
        "media_grants": grants_view(db, device),
        "server_time": iso(utcnow()),
    }


@router.post("/device/heartbeat")
def heartbeat(
    payload: Heartbeat,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    device.last_seen_at = utcnow()
    if payload.battery_pct is not None:
        device.battery_pct = payload.battery_pct
    if payload.charging is not None:
        device.charging = payload.charging
    if payload.storage_free_mb is not None:
        device.storage_free_mb = payload.storage_free_mb
    if payload.storage_total_mb is not None:
        device.storage_total_mb = payload.storage_total_mb
    if payload.connectivity:
        device.connectivity = payload.connectivity[:40]
    if payload.timezone:
        device.timezone = payload.timezone[:64]
    if payload.app_version:
        device.app_version = payload.app_version[:40]
    device.health_at = utcnow()
    db.commit()
    _notify_family(
        device,
        {
            "type": "heartbeat",
            "battery_pct": device.battery_pct,
            "last_seen_at": iso(device.last_seen_at),
            "connectivity": device.connectivity,
        },
    )
    return {"ok": True, "server_time": iso(utcnow())}


@router.get("/device/consents")
def get_consents(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    rows = db.query(Consent).filter(Consent.device_id == device.id).all()
    return {
        "consents": [
            {
                "category": row.data_category,
                "granted": bool(row.granted),
                "updated_at": iso(row.updated_at),
            }
            for row in sorted(rows, key=lambda r: r.data_category)
        ]
    }


@router.post("/consents")
def update_consent(
    payload: ConsentUpdate,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    """Only the Companion itself may change consent - never the parent."""
    row = (
        db.query(Consent)
        .filter(Consent.device_id == device.id, Consent.data_category == payload.category)
        .one_or_none()
    )
    if row is None:
        row = Consent(device_id=device.id, data_category=payload.category)
        db.add(row)
    row.granted = payload.granted
    row.granted_at = utcnow() if payload.granted else row.granted_at
    row.revoked_at = None if payload.granted else utcnow()
    row.updated_at = utcnow()
    row.policy_version = 1
    audit(
        db,
        device.family_id,
        "consent.updated",
        device_id=device.id,
        category=payload.category,
        granted=payload.granted,
    )
    db.commit()
    _notify_family(
        device, {"type": "consent", "category": payload.category, "granted": payload.granted}
    )
    return {"ok": True, "category": payload.category, "granted": payload.granted}


@router.post("/locations")
def upload_locations(
    payload: LocationUpload,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    require_consent(db, device, "location")
    fences = (
        db.query(Geofence)
        .filter(Geofence.family_id == device.family_id, Geofence.enabled.is_(True))
        .all()
    )
    accepted = 0
    rejected: list[dict] = []
    emitted: list[dict] = []

    for point in payload.points:
        if not (-90 <= point.latitude <= 90) or not (-180 <= point.longitude <= 180):
            rejected.append({"event_id": point.event_id, "reason": "coordinate_out_of_range"})
            continue
        captured = parse_dt(point.captured_at) if point.captured_at else utcnow()
        quality = geo.classify_point(
            point.latitude, point.longitude, point.accuracy_m, captured, utcnow()
        )
        if quality == "invalid":
            rejected.append({"event_id": point.event_id, "reason": "invalid"})
            continue
        if point.event_id:
            duplicate = (
                db.query(Location)
                .filter(Location.device_id == device.id, Location.event_id == point.event_id)
                .one_or_none()
            )
            if duplicate:
                continue

        row = Location(
            device_id=device.id,
            latitude=point.latitude,
            longitude=point.longitude,
            accuracy_m=point.accuracy_m,
            captured_at=captured,
            quality=quality,
            event_id=point.event_id,
        )
        db.add(row)
        db.flush()
        accepted += 1
        if quality == "good":
            emitted.extend(geo.evaluate_geofences(db, device, row, fences))

    device.last_seen_at = utcnow()
    if accepted:
        audit(db, device.family_id, "location.ingested", device_id=device.id, points=accepted)
    db.commit()

    if accepted:
        latest = (
            db.query(Location)
            .filter(Location.device_id == device.id)
            .order_by(Location.captured_at.desc())
            .first()
        )
        _notify_family(
            device,
            {
                "type": "location",
                "point": {
                    "lat": latest.latitude,
                    "lon": latest.longitude,
                    "accuracy_m": latest.accuracy_m,
                    "captured_at": iso(latest.captured_at),
                    "quality": latest.quality,
                },
            },
        )
    for event in emitted:
        _notify_family(device, {"type": "geofence_event", **event})
    return {"accepted": accepted, "rejected": rejected, "geofence_events": emitted}


@router.post("/device/usage/events")
def upload_usage(
    payload: UsageUpload,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    require_consent(db, device, "usage")
    events = [item.model_dump() for item in payload.events]
    result = usage.ingest_events(db, device, events)
    audit(db, device.family_id, "usage.ingested", device_id=device.id, **result)
    db.commit()
    _notify_family(device, {"type": "usage", **result})
    return result


@router.get("/device/usage/pending")
def pending_sessions(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    rows = db.query(UsageOpenSession).filter(UsageOpenSession.device_id == device.id).all()
    return {
        "open": [
            {"package": row.package_name, "started_at": iso(row.started_at)} for row in rows
        ]
    }


@router.post("/device/apps")
def upload_apps(
    payload: AppUpload,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    require_consent(db, device, "usage")
    existing = {
        row.package_name: row for row in db.query(AppCatalog).filter(AppCatalog.device_id == device.id)
    }
    now = utcnow()
    for app in payload.apps:
        row = existing.get(app.package_name)
        if row is None:
            row = AppCatalog(device_id=device.id, package_name=app.package_name)
            db.add(row)
        row.label = app.label[:120] or app.package_name.split(".")[-1].title()
        row.category = app.category[:60] or "Other"
        row.version_name = app.version_name[:40]
        row.observed_at = now
    db.commit()
    return {"ok": True, "count": len(payload.apps)}


@router.post("/device/notifications")
def upload_notifications(
    payload: NotificationUpload,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    require_consent(db, device, "notifications")
    policy = (
        db.query(Policy)
        .filter(Policy.device_id == device.id, Policy.policy_type == "notifications")
        .one_or_none()
    )
    config = policy.config_json or {} if policy else {}
    mode = config.get("mode", "metadata_only")
    if config.get("paused") or mode == "off":
        return {"stored": 0, "skipped": len(payload.items), "reason": "notifications paused"}
    allowlist = [p for p in (config.get("allowlist") or []) if isinstance(p, str)]

    stored = 0
    for item in payload.items:
        if allowlist and item.package not in allowlist:
            continue
        if item.event_id:
            duplicate = (
                db.query(Notification)
                .filter(Notification.device_id == device.id, Notification.event_id == item.event_id)
                .one_or_none()
            )
            if duplicate:
                continue
        db.add(
            Notification(
                device_id=device.id,
                package_name=item.package[:200],
                category=item.category[:60],
                title_redacted=redact_title(item.title, mode),
                posted_at=parse_dt(item.posted_at) if item.posted_at else utcnow(),
                event_id=item.event_id,
            )
        )
        stored += 1
    db.commit()
    return {"stored": stored, "skipped": len(payload.items) - stored, "mode": mode}


@router.get("/device/policies")
def device_policies(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    rows = db.query(Policy).filter(Policy.device_id == device.id).all()
    return {"policies": [policy_payload(db, p) for p in rows]}


@router.post("/device/policies/{policy_id}/ack")
def ack_policy(
    policy_id: str,
    payload: PolicyAckSchema,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    policy = db.get(Policy, policy_id)
    if policy is None or policy.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Policy not found for this device")
    if payload.applied_version > policy.version:
        raise HTTPException(status.HTTP_409_CONFLICT, "Unknown policy version")
    db.add(
        PolicyAck(
            policy_id=policy.id,
            device_id=device.id,
            applied_version=payload.applied_version,
            status=payload.status[:24],
            note=payload.note[:240],
        )
    )
    audit(
        db,
        device.family_id,
        "policy.acknowledged",
        device_id=device.id,
        policy_type=policy.policy_type,
        version=payload.applied_version,
        status=payload.status,
    )
    db.commit()
    _notify_family(
        device,
        {
            "type": "policy_ack",
            "policy_type": policy.policy_type,
            "version": payload.applied_version,
            "status": payload.status,
        },
    )
    return {"ok": True}


@router.get("/device/media-grants")
def device_media_grants(
    db: Session = Depends(get_db), device: Device = Depends(current_device)
):
    """What this phone has already approved, so the app can show and change it."""
    return {"grants": grants_view(db, device), "capabilities": list(CAPABILITIES)}


@router.post("/device/media-grants")
def set_device_media_grant(
    payload: MediaGrantCreate,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    """Approve a capability once (bounded, or until it is switched off).

    This is the phone holder's decision, so only a device credential may create it.
    """
    grant = upsert_grant(
        db,
        device,
        payload.capability,
        payload.hours,
        payload.max_session_seconds,
    )
    audit(
        db,
        device.family_id,
        "media.grant.created",
        device_id=device.id,
        capability=payload.capability,
        hours=payload.hours,
        max_session_seconds=grant.max_session_seconds,
    )
    db.commit()
    view = grant_payload(grant)
    _notify_family(device, {"type": "media_grant", "grant": view})
    return view


@router.delete("/device/media-grants/{capability}")
def clear_device_media_grant(
    capability: str,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    grant, closed = revoke_grant(db, device, capability, "revoked on the phone")
    audit(
        db,
        device.family_id,
        "media.grant.revoked",
        device_id=device.id,
        capability=capability,
        by="device",
    )
    db.commit()
    view = grant_payload(grant)
    _notify_family(device, {"type": "media_grant", "grant": view})
    return {"ok": True, "grant": view, "closed_sessions": closed}


@router.get("/device/session-requests")
def session_requests(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    rows = (
        db.query(MediaSession)
        .filter(
            MediaSession.device_id == device.id,
            MediaSession.status.in_(["WAITING_FOR_DEVICE", "ACTIVE"]),
        )
        .order_by(MediaSession.requested_at.desc())
        .all()
    )
    return {"sessions": [session_payload(row, device) for row in rows]}


@router.post("/media-sessions/{session_id}/decision")
def session_decision(
    session_id: str,
    payload: MediaDecision,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    session = db.get(MediaSession, session_id)
    if session is None or session.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session request not found")
    if session.status != "WAITING_FOR_DEVICE":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Session is {session.status}")
    if session.approval_expires_at and session.approval_expires_at < utcnow():
        session.status = "EXPIRED"
        session.ended_at = utcnow()
        db.commit()
        raise HTTPException(status.HTTP_410_GONE, "Session request expired")

    now = utcnow()
    if payload.decision == "approve":
        session.status = "ACTIVE"
        session.approved_at = now
        session.started_at = now
        session.approval_expires_at = None
        action, result = "session.approved", "active"
        if payload.remember_hours > 0:
            # "Approve and stop asking": a bounded standing grant for each capability
            # this session uses, so camera-with-sound stores both halves.
            try:
                from .media_grants import capabilities_for, upsert_grant

                first_grant = None
                for capability in capabilities_for(session.type):
                    grant = upsert_grant(
                        db,
                        device,
                        capability,
                        payload.remember_hours,
                        session.max_duration_s,
                    )
                    first_grant = first_grant or grant
                    audit(
                        db,
                        device.family_id,
                        "media.grant.created",
                        device_id=device.id,
                        capability=grant.capability,
                        hours=payload.remember_hours,
                        session_id=session.id,
                    )
                session.auto_approved = False
                session.grant_id = first_grant.id if first_grant else None
            except HTTPException:
                # Consent was withdrawn between the request and the decision: the
                # session itself still stands, the standing grant is simply not made.
                pass
    else:
        session.status = "DENIED"
        session.denial_reason = payload.reason[:240]
        session.ended_at = now
        action, result = "session.denied", "denied"
        signal_hub.close_session_threadsafe(session.id, "denied")
    audit(db, device.family_id, action, device_id=device.id, session_id=session.id,
          session_type=session.type)
    db.commit()
    _notify_family(device, {"type": "session", "session": session_payload(session, device)})
    return {"status": session.status, "session": session_payload(session, device), "result": result}


@router.post("/media-sessions/{session_id}/stop")
def stop_session(
    session_id: str,
    db: Session = Depends(get_db),
    actor=Depends(optional_actor),
):
    session = db.get(MediaSession, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    if actor.kind == "device":
        if session.device_id != actor.device.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
        device = actor.device
    else:
        device = family_device(db, actor.user, session.device_id)
    if session.status in ("ENDED", "STOPPED", "DENIED", "EXPIRED", "REVOKED"):
        # Idempotent: a session that already ended cannot be restarted, and the caller
        # gets the terminal state instead of an error.
        return {
            "ok": True,
            "already_ended": True,
            "session": session_payload(session, device),
        }
    session.status = "REVOKED" if actor.kind == "user" else "STOPPED"
    session.ended_at = utcnow()
    signal_hub.close_session_threadsafe(session.id, "stopped")
    audit(
        db,
        device.family_id,
        "session.stopped",
        actor_user_id=actor.user.id if actor.user else None,
        device_id=device.id,
        session_id=session.id,
        by=actor.kind,
    )
    db.commit()
    _notify_family(device, {"type": "session", "session": session_payload(session, device)})
    return {"ok": True, "session": session_payload(session, device)}


@router.get("/device/commands")
def device_commands(db: Session = Depends(get_db), device: Device = Depends(current_device)):
    rows = (
        db.query(DeviceCommand)
        .filter(DeviceCommand.device_id == device.id, DeviceCommand.status == "pending")
        .order_by(DeviceCommand.created_at.asc())
        .all()
    )
    return {
        "commands": [
            {
                "id": row.id,
                "type": row.type,
                "payload": row.payload_json or {},
                "created_at": iso(row.created_at),
            }
            for row in rows
        ]
    }


@router.post("/device/commands/{command_id}/ack")
def ack_command(
    command_id: str,
    payload: CommandAckSchema,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    command = db.get(DeviceCommand, command_id)
    if command is None or command.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Command not found")
    command.status = payload.status
    command.note = payload.note[:240]
    command.applied_at = utcnow()
    if command.type == "pause_sharing" and payload.status == "applied":
        for row in db.query(Consent).filter(Consent.device_id == device.id).all():
            if row.data_category in ("location", "usage", "notifications"):
                row.granted = False
                row.revoked_at = utcnow()
                row.updated_at = utcnow()
    audit(
        db,
        device.family_id,
        "command.acknowledged",
        device_id=device.id,
        command=command.type,
        status=payload.status,
    )
    db.commit()
    _notify_family(
        device,
        {
            "type": "command_ack",
            "command": command.type,
            "status": payload.status,
            "note": payload.note,
        },
    )
    return {"ok": True}
