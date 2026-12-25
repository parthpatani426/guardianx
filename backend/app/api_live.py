"""Live family monitoring: presence board, event replay and parent-child check-ins.

The family websocket (`/v1/ws`) pushes events as they happen, but a socket drops. These
routes are the durable half: one call builds the current board, one replays what was
missed since a cursor, and the check-in pair connects the parent and the child's phone
without turning on continuous location sharing.
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .deps import (
    audit,
    current_device,
    current_user,
    enforce_rate_limit,
    family_device,
    membership,
)
from .events import device_hub, hub, notify_device
from .models import (
    AuditEvent,
    CheckIn,
    Device,
    DeviceLink,
    FamilyMember,
    Location,
    MediaSession,
    User,
)
from .schemas import CheckInAnswer, CheckInRequest
from .timeutil import iso, parse_dt, utcnow

router = APIRouter(prefix="/v1")

# A phone that sent a heartbeat recently, or holds an open socket, counts as online.
PRESENCE_SECONDS = settings.presence_seconds


def _cursor(dt) -> str:
    """A timestamp precise enough to resume from: `iso()` drops the microseconds."""
    return dt.isoformat(timespec="microseconds") + "Z"


def _latest_point(db: Session, device_id: str) -> Location | None:
    return (
        db.query(Location)
        .filter(Location.device_id == device_id)
        .order_by(Location.captured_at.desc())
        .first()
    )


def check_in_payload(row: CheckIn, device: Device | None = None) -> dict:
    payload = {
        "id": row.id,
        "family_id": row.family_id,
        "device_id": row.device_id,
        "requested_by": row.requested_by,
        "prompt": row.prompt,
        "status": row.status,
        "message": row.message,
        "location": (
            {
                "lat": row.latitude,
                "lon": row.longitude,
                "accuracy_m": row.accuracy_m,
            }
            if row.latitude is not None and row.longitude is not None
            else None
        ),
        "requested_at": iso(row.requested_at),
        "expires_at": iso(row.expires_at),
        "answered_at": iso(row.answered_at),
    }
    if device is not None:
        payload["device_label"] = device.label
    return payload


def _presence(device: Device, now) -> dict:
    socket_open = device_hub.client_count(device.id) > 0
    seconds = (
        (now - device.last_seen_at).total_seconds() if device.last_seen_at is not None else None
    )
    return {
        "socket": socket_open,
        "online": bool(socket_open or (seconds is not None and seconds <= PRESENCE_SECONDS)),
        "last_seen_at": iso(device.last_seen_at),
        "seconds_since_seen": int(seconds) if seconds is not None else None,
    }


@router.get("/families/{family_id}/live")
def live_board(
    family_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    """One snapshot of the whole family: who is connected, where each phone is, what waits."""
    membership(db, user, family_id)
    now = utcnow()
    devices = (
        db.query(Device)
        .filter(Device.family_id == family_id, Device.revoked_at.is_(None))
        .order_by(Device.created_at.asc())
        .all()
    )
    links = {
        link.device_id: link
        for link in db.query(DeviceLink).filter(DeviceLink.family_id == family_id).all()
    }
    open_check_ins = (
        db.query(CheckIn)
        .filter(CheckIn.family_id == family_id, CheckIn.status == "open")
        .order_by(CheckIn.requested_at.desc())
        .all()
    )
    members = (
        db.query(FamilyMember, User)
        .join(User, User.id == FamilyMember.user_id)
        .filter(FamilyMember.family_id == family_id)
        .all()
    )

    device_rows = []
    for device in devices:
        point = _latest_point(db, device.id)
        sessions = (
            db.query(MediaSession)
            .filter(
                MediaSession.device_id == device.id,
                MediaSession.status.in_(["WAITING_FOR_DEVICE", "ACTIVE"]),
            )
            .order_by(MediaSession.requested_at.desc())
            .all()
        )
        link = links.get(device.id)
        device_rows.append(
            {
                "id": device.id,
                "label": device.label,
                "model": device.model,
                "os_version": device.os_version,
                "app_version": device.app_version,
                "status": device.status,
                "relationship_label": link.relationship_label if link else None,
                "linked_at": iso(link.linked_at) if link else None,
                "presence": _presence(device, now),
                "battery_pct": device.battery_pct,
                "charging": device.charging,
                "connectivity": device.connectivity,
                "latest_location": (
                    {
                        "lat": point.latitude,
                        "lon": point.longitude,
                        "accuracy_m": point.accuracy_m,
                        "captured_at": iso(point.captured_at),
                        "quality": point.quality,
                    }
                    if point
                    else None
                ),
                "sessions": {"waiting": sum(1 for s in sessions if s.status != "ACTIVE"),
                             "active": sum(1 for s in sessions if s.status == "ACTIVE")},
                "open_check_ins": sum(1 for row in open_check_ins if row.device_id == device.id),
            }
        )

    return {
        "family_id": family_id,
        "server_time": iso(now),
        "presence_window_seconds": PRESENCE_SECONDS,
        "watchers": hub.client_count(family_id),
        "devices": device_rows,
        "members": [
            {
                "user_id": member.user_id,
                "display_name": account.display_name,
                "email": account.email,
                "role": member.role,
            }
            for member, account in members
        ],
        "open_check_ins": [
            check_in_payload(row, db.get(Device, row.device_id)) for row in open_check_ins
        ],
    }


@router.get("/families/{family_id}/events")
def replay_events(
    family_id: str,
    since: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """What happened while the websocket was closed. Pass the last cursor back to catch up."""
    membership(db, user, family_id)
    limit = max(1, min(limit, 200))
    query = db.query(AuditEvent).filter(AuditEvent.family_id == family_id)
    if since:
        query = query.filter(AuditEvent.created_at > parse_dt(since))
    rows = query.order_by(AuditEvent.created_at.desc()).limit(limit).all()
    events = [
        {
            "id": row.id,
            "action": row.action,
            "result": row.result,
            "actor_user_id": row.actor_user_id,
            "device_id": row.device_id,
            "at": iso(row.created_at),
            "metadata": row.metadata_json or {},
        }
        for row in reversed(rows)
    ]
    # rows arrive newest first, so rows[0] is the resume point for the next call.
    return {
        "cursor": _cursor(rows[0].created_at) if rows else since,
        "server_time": iso(utcnow()),
        "events": events,
    }


@router.post("/devices/{device_id}/check-ins", status_code=status.HTTP_201_CREATED)
def request_check_in(
    device_id: str,
    payload: CheckInRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Parent asks the child's phone for a quick answer. One open question per phone."""
    device = family_device(db, user, device_id)
    enforce_rate_limit(request, f"check-in:{device.id}", 12, 600)
    now = utcnow()
    db.query(CheckIn).filter(CheckIn.device_id == device.id, CheckIn.status == "open").update(
        {"status": "expired"}, synchronize_session=False
    )
    row = CheckIn(
        family_id=device.family_id,
        device_id=device.id,
        requested_by=user.id,
        prompt=payload.prompt.strip()[:240] or "Where are you?",
        status="open",
        requested_at=now,
        expires_at=now + timedelta(minutes=payload.minutes),
    )
    db.add(row)
    audit(
        db,
        device.family_id,
        "check_in.requested",
        actor_user_id=user.id,
        device_id=device.id,
        prompt=row.prompt,
    )
    db.commit()
    view = check_in_payload(row, device)
    hub.publish(device.family_id, {"type": "check_in_request", "check_in": view})
    notify_device(device.id, {"type": "check_in_request", "check_in": view})
    return view


@router.get("/devices/{device_id}/check-ins")
def device_check_ins(
    device_id: str,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    device = family_device(db, user, device_id)
    rows = (
        db.query(CheckIn)
        .filter(CheckIn.device_id == device.id)
        .order_by(CheckIn.requested_at.desc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    return {"check_ins": [check_in_payload(row, device) for row in rows]}


@router.get("/device/check-ins")
def companion_check_ins(
    db: Session = Depends(get_db), device: Device = Depends(current_device)
):
    """The phone's own view: open questions first, then what it answered before."""
    rows = (
        db.query(CheckIn)
        .filter(CheckIn.device_id == device.id)
        .order_by(CheckIn.requested_at.desc())
        .limit(20)
        .all()
    )
    return {
        "open": [check_in_payload(row) for row in rows if row.status == "open"],
        "check_ins": [check_in_payload(row) for row in rows],
        "server_time": iso(utcnow()),
    }


@router.post("/device/check-ins", status_code=status.HTTP_201_CREATED)
def answer_check_in(
    payload: CheckInAnswer,
    db: Session = Depends(get_db),
    device: Device = Depends(current_device),
):
    """The phone answers the latest open question, or starts one on its own."""
    now = utcnow()
    if payload.request_id:
        row = db.get(CheckIn, payload.request_id)
        if row is None or row.device_id != device.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Check-in request not found")
        if row.status != "open":
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This check-in is already answered or expired"
            )
    else:
        row = (
            db.query(CheckIn)
            .filter(CheckIn.device_id == device.id, CheckIn.status == "open")
            .order_by(CheckIn.requested_at.desc())
            .first()
        )
        if row is None:
            row = CheckIn(
                family_id=device.family_id,
                device_id=device.id,
                prompt="",
                status="open",
                requested_at=now,
            )
            db.add(row)
            db.flush()

    row.message = payload.message.strip()[:500]
    if payload.latitude is not None and payload.longitude is not None:
        row.latitude = payload.latitude
        row.longitude = payload.longitude
        row.accuracy_m = payload.accuracy_m
    row.status = "answered"
    row.answered_at = now
    device.last_seen_at = now
    audit(
        db,
        device.family_id,
        "check_in.answered",
        device_id=device.id,
        check_in_id=row.id,
        has_location=row.latitude is not None,
    )
    db.commit()
    view = check_in_payload(row, device)
    hub.publish(device.family_id, {"type": "check_in", "check_in": view})
    return view


@router.post("/devices/{device_id}/presence")
def record_presence(
    device_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    """Ask the phone to open its socket now, so the console shows a live link."""
    device = family_device(db, user, device_id)
    notify_device(device.id, {"type": "ping", "at": iso(utcnow())})
    return {"ok": True, "socket_open": device_hub.client_count(device.id) > 0}
