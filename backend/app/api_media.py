"""Live session signalling endpoints (WebRTC SDP/ICE relay, no media storage)."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal, get_db
from .deps import audit, current_user, family_device, expire_sessions
from .media import ALLOWED_KINDS, MAX_SIGNAL_BYTES, ice_servers, signal_hub
from .models import Device, DeviceToken, FamilyMember, MediaSession, User
from .security import decode_token, hash_token
from .services.provisioning import session_payload
from .timeutil import iso, utcnow

router = APIRouter(prefix="/v1")
log = logging.getLogger("guardianx.media.api")


def _session_or_404(db: Session, session_id: str) -> MediaSession:
    session = db.get(MediaSession, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    return session


def _role_for(db: Session, token: str, session: MediaSession, device: Device) -> str | None:
    """A family member is a viewer; the session's own device is the sharer."""
    payload = decode_token(token or "")
    if payload and payload.get("k") == "user":
        user = db.get(User, payload["sub"])
        if user is not None and user.disabled_at is None:
            member = (
                db.query(FamilyMember)
                .filter(
                    FamilyMember.family_id == device.family_id,
                    FamilyMember.user_id == user.id,
                )
                .one_or_none()
            )
            if member is not None:
                return "viewer"
    if token:
        record = (
            db.query(DeviceToken)
            .filter(
                DeviceToken.token_hash == hash_token(token),
                DeviceToken.revoked_at.is_(None),
            )
            .one_or_none()
        )
        if record is not None and record.device_id == session.device_id:
            return "sharer"
    return None


def _record(session: MediaSession, action: str, role: str) -> None:
    """Accountability without payloads: who opened/closed a live channel."""
    db = SessionLocal()
    try:
        device = db.get(Device, session.device_id)
        if device is not None:
            audit(
                db,
                device.family_id,
                action,
                device_id=device.id,
                session_id=session.id,
                role=role,
                session_type=session.type,
            )
            db.commit()
    except Exception:  # noqa: BLE001 - audit must never break signalling
        log.warning("could not write media audit event", exc_info=True)
    finally:
        db.close()


@router.get("/media-sessions/{session_id}")
def read_session(
    session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    session = _session_or_404(db, session_id)
    device = family_device(db, user, session.device_id)
    return session_payload(session, device)


@router.get("/media-sessions/{session_id}/ice")
def session_ice(
    session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    expire_sessions(db)
    session = _session_or_404(db, session_id)
    device = family_device(db, user, session.device_id)
    if session.status != "ACTIVE":
        raise HTTPException(status.HTTP_409_CONFLICT, "Session is not active")
    return {
        "session_id": session.id,
        "ice_servers": ice_servers(session.id),
        "ttl_seconds": settings.media_ttl_seconds,
        "transport": "webrtc-p2p",
        "recording": False,
        "expires_at": iso(session.ended_at)
        or (
            iso(session.started_at + timedelta(seconds=session.max_duration_s))
            if session.started_at
            else None
        ),
        "device_label": device.label,
    }


@router.websocket("/media-sessions/{session_id}/ws")
async def media_socket(
    websocket: WebSocket,
    session_id: str,
    token: str = Query(default=""),
):
    """Relay SDP/ICE between the approved device and one family viewer."""
    if not settings.media_enabled:
        await websocket.close(code=4404)
        return

    db = SessionLocal()
    try:
        expire_sessions(db)
        session = db.get(MediaSession, session_id)
        if session is None:
            await websocket.close(code=4404)
            return
        device = db.get(Device, session.device_id)
        if device is None or device.revoked_at is not None:
            await websocket.close(code=4403)
            return
        role = _role_for(db, token, session, device)
        if role is None:
            await websocket.close(code=4403)
            return
        if session.status != "ACTIVE":
            await websocket.close(code=4409)
            return
        info = {
            "session_id": session.id,
            "session_type": session.type,
            "role": role,
            "device_id": device.id,
            "max_duration_s": session.max_duration_s,
            "started_at": iso(session.started_at),
        }
    finally:
        db.close()

    await signal_hub.join(session_id, role, websocket)
    _record(session, "media.channel_opened", role)
    try:
        await websocket.send_json(
            {
                "type": "joined",
                **info,
                "ice_servers": ice_servers(session_id),
                "transport": "webrtc-p2p",
                "recording": False,
            }
        )
        while True:
            raw = await websocket.receive_text()
            if len(raw) > MAX_SIGNAL_BYTES:
                await websocket.close(code=4400, reason="signal too large")
                break
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = message.get("kind")
            if kind not in ALLOWED_KINDS:
                continue
            await signal_hub.relay(session_id, role, message)
            if kind == "bye":
                break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.debug("media socket closed unexpectedly", exc_info=True)
    finally:
        signal_hub.disconnect(session_id, role, websocket)
        _record(session, "media.channel_closed", role)
