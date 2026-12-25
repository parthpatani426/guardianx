"""Parent-facing reports, policies, geofences and media-session requests."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .deps import (
    audit,
    current_user,
    enforce_rate_limit,
    expire_sessions,
    family_device,
    membership,
)
from .events import hub, notify_device
from .media_grants import (
    CAPABILITIES,
    active_grant,
    grant_payload,
    grants_view,
    revoke_grant,
)
from .models import (
    AppCatalog,
    AuditEvent,
    CheckIn,
    Consent,
    Device,
    DeviceCommand,
    DeviceLink,
    DeviceToken,
    EnrollmentToken,
    Family,
    Geofence,
    GeofenceEvent,
    GeofenceState,
    Location,
    MediaSession,
    Notification,
    Policy,
    PolicyAck,
    UsageDaily,
    UsageOpenSession,
    User,
)
from .schemas import (
    CommandCreate,
    GeofenceCreate,
    GeofenceUpdate,
    MediaSessionCreate,
    PolicyEvaluate,
    PolicyUpdate,
)
from .services import geo, policy as policy_service, usage
from .services.provisioning import policy_payload, session_payload
from .timeutil import day_bounds_utc, iso, local_date, parse_dt, to_local, utcnow

router = APIRouter(prefix="/v1")


# ---------------------------------------------------------------- reports


@router.get("/devices/{device_id}/locations")
def device_locations(
    device_id: str,
    day: str | None = None,
    days: int = 1,
    limit: int = 500,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    limit = max(1, min(limit, 2000))
    if day:
        start, end = day_bounds_utc(day, device.timezone)
        query = db.query(Location).filter(
            Location.device_id == device.id,
            Location.captured_at >= start,
            Location.captured_at < end,
        )
    else:
        days = max(1, min(days, 14))
        query = db.query(Location).filter(
            Location.device_id == device.id,
            Location.captured_at >= utcnow() - timedelta(days=days),
        )
    points = query.order_by(Location.captured_at.desc()).limit(limit).all()
    route = geo.build_route(points)
    fences = (
        db.query(Geofence)
        .filter(Geofence.family_id == device.family_id, Geofence.enabled.is_(True))
        .all()
    )
    states = {
        row.geofence_id: row.state
        for row in db.query(GeofenceState).filter(GeofenceState.device_id == device.id).all()
    }
    route["geofences"] = [
        {
            "id": fence.id,
            "name": fence.name,
            "center_lat": fence.center_lat,
            "center_lon": fence.center_lon,
            "radius_m": fence.radius_m,
            "state": states.get(fence.id, "UNKNOWN"),
        }
        for fence in fences
    ]
    route["retention_days"] = settings.location_retention_days
    return route


@router.get("/devices/{device_id}/usage")
def device_usage(
    device_id: str,
    day: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    summary = usage.usage_summary(db, device, day)
    limits = (
        db.query(Policy)
        .filter(Policy.device_id == device.id, Policy.policy_type == "screen_time")
        .one_or_none()
    )
    config = (limits.config_json or {}) if limits else {}
    blocks = db.query(AppCatalog).filter(AppCatalog.device_id == device.id).all()
    labels = {app.package_name: app for app in blocks}
    summary["app_limits"] = [
        {
            "package_name": package,
            "label": (labels[package].label if package in labels else package.split(".")[-1].title()),
            "minutes": (setting or {}).get("daily_minutes", 0),
            "enabled": bool((setting or {}).get("enabled")),
            "used_seconds": next(
                (app["seconds"] for app in summary["apps"] if app["package_name"] == package), 0
            ),
        }
        for package, setting in (config.get("app_limits") or {}).items()
    ]
    summary["daily_limit_minutes"] = config.get("daily_limit_minutes")
    summary["policy_enabled"] = config.get("enabled", True)
    summary["always_allowed"] = config.get("always_allowed", [])
    return summary


@router.get("/devices/{device_id}/activity")
def device_activity(
    device_id: str,
    limit: int = 40,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    limit = max(1, min(limit, 100))
    items: list[dict] = []

    fences = {
        fence.id: fence.name
        for fence in db.query(Geofence).filter(Geofence.family_id == device.family_id).all()
    }
    for row in (
        db.query(GeofenceEvent)
        .filter(GeofenceEvent.device_id == device.id)
        .order_by(GeofenceEvent.occurred_at.desc())
        .limit(limit)
        .all()
    ):
        items.append(
            {
                "kind": "geofence",
                "at": iso(row.occurred_at),
                "title": f"{'Arrived at' if row.event_type == 'INSIDE' else 'Left'} {fences.get(row.geofence_id, 'a place')}",
                "detail": f"{row.distance_m:.0f} m from centre" if row.distance_m else "",
                "device_id": device.id,
            }
        )
    for row in (
        db.query(Notification)
        .filter(Notification.device_id == device.id)
        .order_by(Notification.posted_at.desc())
        .limit(limit)
        .all()
    ):
        if not row.title_redacted and row.category == "other":
            continue  # metadata-only mode keeps no content, and no noise either
        items.append(
            {
                "kind": "notification",
                "at": iso(row.posted_at),
                "title": row.title_redacted or f"{row.package_name.split('.')[-1].title()} notification",
                "detail": row.category,
                "device_id": device.id,
            }
        )
    for row in (
        db.query(MediaSession)
        .filter(MediaSession.device_id == device.id)
        .order_by(MediaSession.requested_at.desc())
        .limit(limit)
        .all()
    ):
        items.append(
            {
                "kind": "session",
                "at": iso(row.requested_at),
                "title": f"{row.type.replace('_', ' ').title()} session {row.status.replace('_', ' ').lower()}",
                "detail": row.purpose,
                "device_id": device.id,
            }
        )
    for row in (
        db.query(CheckIn)
        .filter(CheckIn.device_id == device.id)
        .order_by(CheckIn.requested_at.desc())
        .limit(limit)
        .all()
    ):
        items.append(
            {
                "kind": "check_in",
                "at": iso(row.answered_at or row.requested_at),
                "title": (
                    "Check-in answered" if row.status == "answered" else "Check-in asked"
                ),
                "detail": row.message or row.prompt,
                "device_id": device.id,
            }
        )
    for row in (
        db.query(DeviceCommand)
        .filter(DeviceCommand.device_id == device.id)
        .order_by(DeviceCommand.created_at.desc())
        .limit(limit)
        .all()
    ):
        items.append(
            {
                "kind": "command",
                "at": iso(row.created_at),
                "title": f"{row.type.replace('_', ' ').title()} · {row.status}",
                "detail": row.note,
                "device_id": device.id,
            }
        )
    items.sort(key=lambda item: item["at"] or "", reverse=True)
    return {"activity": items[:limit]}


@router.get("/devices/{device_id}/screen-time/evaluate")
def evaluate_screen_time(
    device_id: str,
    package: str,
    at: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    record = (
        db.query(Policy)
        .filter(Policy.device_id == device.id, Policy.policy_type == "screen_time")
        .one_or_none()
    )
    config = (record.config_json or {}) if record else {}
    now = to_local(parse_dt(at), device.timezone) if at else to_local(utcnow(), device.timezone)
    result = policy_service.evaluate(
        config,
        package,
        now,
        usage.app_seconds_today(db, device, package),
        usage.device_seconds_today(db, device),
    )
    result.update(
        {
            "package": package,
            "evaluated_at": now.isoformat(),
            "policy_version": record.version if record else None,
            "app_seconds_today": usage.app_seconds_today(db, device, package),
            "device_seconds_today": usage.device_seconds_today(db, device),
        }
    )
    return result


# ---------------------------------------------------------------- policies


@router.get("/devices/{device_id}/policies")
def list_policies(
    device_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    device = family_device(db, user, device_id)
    rows = db.query(Policy).filter(Policy.device_id == device.id).all()
    return {"policies": [policy_payload(db, row) for row in rows]}


@router.put("/devices/{device_id}/policies/{policy_type}")
def update_policy(
    device_id: str,
    policy_type: str,
    payload: PolicyUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if policy_type not in ("screen_time", "notifications", "location", "files"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown policy type")
    device = family_device(db, user, device_id)
    record = (
        db.query(Policy)
        .filter(Policy.device_id == device.id, Policy.policy_type == policy_type)
        .one_or_none()
    )
    if record is None:
        record = Policy(device_id=device.id, policy_type=policy_type, config_json={}, version=0)
        db.add(record)
    new_version = (payload.version if payload.version is not None else record.version + 1)
    if new_version <= record.version and payload.version is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Policy version must increase")
    record.config_json = payload.config
    record.version = new_version
    record.updated_at = utcnow()
    audit(
        db,
        device.family_id,
        "policy.updated",
        actor_user_id=user.id,
        device_id=device.id,
        policy_type=policy_type,
        version=new_version,
    )
    db.commit()
    hub.publish(
        device.family_id,
        {
            "type": "policy_updated",
            "device_id": device.id,
            "policy": policy_payload(db, record),
        },
    )
    return policy_payload(db, record)


# ---------------------------------------------------------------- geofences


@router.get("/geofences")
def list_geofences(
    family_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    membership(db, user, family_id)
    rows = (
        db.query(Geofence)
        .filter(Geofence.family_id == family_id)
        .order_by(Geofence.created_at.asc())
        .all()
    )
    return {
        "geofences": [
            {
                "id": row.id,
                "name": row.name,
                "center_lat": row.center_lat,
                "center_lon": row.center_lon,
                "radius_m": row.radius_m,
                "enabled": row.enabled,
                "created_at": iso(row.created_at),
            }
            for row in rows
        ]
    }


@router.post("/geofences", status_code=status.HTTP_201_CREATED)
def create_geofence(
    payload: GeofenceCreate, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    membership(db, user, payload.family_id)
    fence = Geofence(
        family_id=payload.family_id,
        name=payload.name.strip(),
        center_lat=payload.center_lat,
        center_lon=payload.center_lon,
        radius_m=payload.radius_m,
        enabled=payload.enabled,
    )
    db.add(fence)
    audit(
        db,
        payload.family_id,
        "geofence.created",
        actor_user_id=user.id,
        name=fence.name,
        radius_m=fence.radius_m,
    )
    db.commit()
    return {
        "id": fence.id,
        "name": fence.name,
        "center_lat": fence.center_lat,
        "center_lon": fence.center_lon,
        "radius_m": fence.radius_m,
        "enabled": fence.enabled,
    }


@router.patch("/geofences/{geofence_id}")
def update_geofence(
    geofence_id: str,
    payload: GeofenceUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    fence = db.get(Geofence, geofence_id)
    if fence is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Geofence not found")
    membership(db, user, fence.family_id)
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    moved = "center_lat" in data or "center_lon" in data or "radius_m" in data
    for key, value in data.items():
        setattr(fence, key, value)
    if moved or data.get("enabled") is False:
        db.query(GeofenceState).filter(GeofenceState.geofence_id == fence.id).delete()
    audit(
        db,
        fence.family_id,
        "geofence.updated",
        actor_user_id=user.id,
        name=fence.name,
        changes=list(data.keys()),
    )
    db.commit()
    return {
        "id": fence.id,
        "name": fence.name,
        "center_lat": fence.center_lat,
        "center_lon": fence.center_lon,
        "radius_m": fence.radius_m,
        "enabled": fence.enabled,
    }


@router.delete("/geofences/{geofence_id}")
def delete_geofence(
    geofence_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    fence = db.get(Geofence, geofence_id)
    if fence is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Geofence not found")
    membership(db, user, fence.family_id)
    db.query(GeofenceState).filter(GeofenceState.geofence_id == fence.id).delete()
    db.query(GeofenceEvent).filter(GeofenceEvent.geofence_id == fence.id).delete()
    audit(db, fence.family_id, "geofence.deleted", actor_user_id=user.id, name=fence.name)
    db.delete(fence)
    db.commit()
    return {"ok": True}


@router.get("/families/{family_id}/geofence-events")
def geofence_events(
    family_id: str,
    device_id: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    membership(db, user, family_id)
    query = (
        db.query(GeofenceEvent, Geofence, Device)
        .join(Geofence, Geofence.id == GeofenceEvent.geofence_id)
        .join(Device, Device.id == GeofenceEvent.device_id)
        .filter(Geofence.family_id == family_id)
    )
    if device_id:
        query = query.filter(GeofenceEvent.device_id == device_id)
    rows = query.order_by(GeofenceEvent.occurred_at.desc()).limit(max(1, min(limit, 200))).all()
    return {
        "events": [
            {
                "id": event.id,
                "type": event.event_type,
                "geofence": fence.name,
                "geofence_id": fence.id,
                "device_id": event.device_id,
                "device_label": device.label,
                "occurred_at": iso(event.occurred_at),
                "distance_m": event.distance_m,
            }
            for event, fence, device in rows
        ]
    }


# ---------------------------------------------------------------- sessions


@router.post("/media-sessions", status_code=status.HTTP_201_CREATED)
def request_session(
    payload: MediaSessionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, payload.device_id)
    enforce_rate_limit(request, f"session:{device.id}", 12, 600)
    expire_sessions(db)
    existing = (
        db.query(MediaSession)
        .filter(
            MediaSession.device_id == device.id,
            MediaSession.status.in_(["WAITING_FOR_DEVICE", "ACTIVE"]),
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "A session is already pending or active on this device"
        )
    now = utcnow()
    # Standing access: the phone already approved this capability, so there is nothing
    # to ask again. The session starts bounded by the grant's own per-session cap.
    grant = active_grant(db, device, payload.type)
    requested_seconds = payload.duration_minutes * 60
    if grant is not None:
        session = MediaSession(
            device_id=device.id,
            requester_user_id=user.id,
            type=payload.type,
            status="ACTIVE",
            purpose=payload.purpose[:240],
            max_duration_s=min(requested_seconds, grant.max_session_seconds),
            requested_at=now,
            approval_expires_at=None,
            approved_at=now,
            started_at=now,
            auto_approved=True,
            grant_id=grant.id,
        )
        db.add(session)
        db.flush()
        grant.last_used_at = now
        audit(
            db,
            device.family_id,
            "session.auto_approved",
            actor_user_id=user.id,
            device_id=device.id,
            session_id=session.id,
            session_type=payload.type,
            grant_id=grant.id,
        )
        db.commit()
        view = session_payload(session, device)
        hub.publish(device.family_id, {"type": "session", "session": view})
        notify_device(device.id, {"type": "session", "session": view})
        return view

    session = MediaSession(
        device_id=device.id,
        requester_user_id=user.id,
        type=payload.type,
        status="WAITING_FOR_DEVICE",
        purpose=payload.purpose[:240],
        max_duration_s=requested_seconds,
        requested_at=now,
        approval_expires_at=now + timedelta(minutes=2),
    )
    db.add(session)
    audit(
        db,
        device.family_id,
        "session.requested",
        actor_user_id=user.id,
        device_id=device.id,
        session_type=payload.type,
    )
    db.commit()
    view = session_payload(session, device)
    hub.publish(device.family_id, {"type": "session_request", "session": view})
    notify_device(device.id, {"type": "session_request", "session": view})
    return view


@router.get("/devices/{device_id}/media-grants")
def device_media_grants(
    device_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    """Guardians can see exactly which capabilities the phone has pre-approved."""
    device = family_device(db, user, device_id)
    return {"grants": grants_view(db, device), "capabilities": list(CAPABILITIES)}


@router.delete("/devices/{device_id}/media-grants/{capability}")
def revoke_device_media_grant(
    device_id: str,
    capability: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """A guardian can take standing access away at any moment, without the phone."""
    device = family_device(db, user, device_id)
    grant, closed = revoke_grant(db, device, capability, "revoked by a guardian")
    audit(
        db,
        device.family_id,
        "media.grant.revoked",
        actor_user_id=user.id,
        device_id=device.id,
        capability=capability,
        by="guardian",
    )
    db.commit()
    message = {"type": "media_grant", "grant": grant_payload(grant), "closed_sessions": closed}
    hub.publish(device.family_id, message)
    notify_device(device.id, message)
    return {"ok": True, "grant": grant_payload(grant), "closed_sessions": closed}


@router.get("/families/{family_id}/media-sessions")
def list_sessions(
    family_id: str, limit: int = 20, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    membership(db, user, family_id)
    expire_sessions(db)
    rows = (
        db.query(MediaSession, Device)
        .join(Device, Device.id == MediaSession.device_id)
        .filter(Device.family_id == family_id)
        .order_by(MediaSession.requested_at.desc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    return {"sessions": [session_payload(session, device) for session, device in rows]}


# ---------------------------------------------------------------- commands


@router.post("/devices/{device_id}/commands", status_code=status.HTTP_201_CREATED)
def create_command(
    device_id: str,
    payload: CommandCreate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    command = DeviceCommand(
        device_id=device.id,
        type=payload.type,
        payload_json={"minutes": payload.minutes},
        created_by=user.id,
    )
    db.add(command)
    audit(
        db,
        device.family_id,
        "command.created",
        actor_user_id=user.id,
        device_id=device.id,
        command=payload.type,
    )
    db.commit()
    message = {
        "type": "command",
        "device_id": device.id,
        "command": payload.type,
        "status": "pending",
    }
    hub.publish(device.family_id, message)
    notify_device(device.id, message)
    return {
        "id": command.id,
        "type": command.type,
        "status": command.status,
        "note": (
            "Sent to the Companion. Actions only take effect where Android allows it; "
            "the device reports back if it cannot comply."
        ),
    }


# ---------------------------------------------------------------- data rights


@router.get("/families/{family_id}/export")
def export_family(
    family_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    membership(db, user, family_id)
    family = db.get(Family, family_id)
    devices = db.query(Device).filter(Device.family_id == family_id).all()
    device_ids = [device.id for device in devices] or [""]
    payload = {
        "exported_at": iso(utcnow()),
        "family": {"id": family.id, "name": family.name},
        "devices": [
            {"id": d.id, "label": d.label, "model": d.model, "status": d.status}
            for d in devices
        ],
        "geofences": [
            {"id": f.id, "name": f.name, "radius_m": f.radius_m, "enabled": f.enabled}
            for f in db.query(Geofence).filter(Geofence.family_id == family_id).all()
        ],
        "policies": [
            policy_payload(db, row)
            for row in db.query(Policy).filter(Policy.device_id.in_(device_ids)).all()
        ],
        "usage_daily": [
            {"package": row.package_name, "date": row.local_date, "seconds": row.usage_seconds}
            for row in db.query(UsageDaily).filter(UsageDaily.device_id.in_(device_ids)).all()
        ],
        "locations": [
            {
                "lat": row.latitude,
                "lon": row.longitude,
                "captured_at": iso(row.captured_at),
                "accuracy_m": row.accuracy_m,
            }
            for row in db.query(Location).filter(Location.device_id.in_(device_ids)).all()
        ],
        "audit": [
            {"action": row.action, "created_at": iso(row.created_at), "result": row.result}
            for row in db.query(AuditEvent)
            .filter(AuditEvent.family_id == family_id)
            .order_by(AuditEvent.created_at.desc())
            .all()
        ],
    }
    audit(db, family_id, "family.exported", actor_user_id=user.id)
    db.commit()
    return payload


@router.delete("/families/{family_id}/data")
def delete_family_data(
    family_id: str,
    confirm: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    member = membership(db, user, family_id)
    family = db.get(Family, family_id)
    if member.role != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the family owner can delete data")
    if confirm.strip() != family.name:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Pass confirm=<exact family name> to delete stored data",
        )
    device_ids = [d.id for d in db.query(Device).filter(Device.family_id == family_id).all()]
    if device_ids:
        fence_ids = [f.id for f in db.query(Geofence).filter(Geofence.family_id == family_id).all()]
        if fence_ids:
            db.query(GeofenceState).filter(GeofenceState.geofence_id.in_(fence_ids)).delete(
                synchronize_session=False
            )
            db.query(GeofenceEvent).filter(GeofenceEvent.geofence_id.in_(fence_ids)).delete(
                synchronize_session=False
            )
            db.query(Geofence).filter(Geofence.id.in_(fence_ids)).delete(synchronize_session=False)
        # Keep the audit trail (accountability) but detach it from deleted devices,
        # and drop pairing secrets that can no longer be redeemed.
        db.query(AuditEvent).filter(AuditEvent.device_id.in_(device_ids)).update(
            {AuditEvent.device_id: None}, synchronize_session=False
        )
        db.query(EnrollmentToken).filter(EnrollmentToken.family_id == family_id).delete(
            synchronize_session=False
        )
        device_scoped = (
            GeofenceEvent,
            GeofenceState,
            Location,
            UsageDaily,
            UsageOpenSession,
            AppCatalog,
            Notification,
            MediaSession,
            DeviceCommand,
            PolicyAck,
            Policy,
            Consent,
            DeviceToken,
            DeviceLink,
        )
        for model in device_scoped:
            db.query(model).filter(model.device_id.in_(device_ids)).delete(
                synchronize_session=False
            )
        db.query(Device).filter(Device.id.in_(device_ids)).delete(synchronize_session=False)
    db.commit()
    audit(db, family_id, "family.data_deleted", actor_user_id=user.id, devices=len(device_ids))
    db.commit()
    return {"ok": True, "deleted_devices": len(device_ids)}
