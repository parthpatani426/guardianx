"""WebRTC signalling for live sessions.

The server relays SDP offers/answers and ICE candidates between the two peers of
an *already approved* media session. Audio/video/screen frames never touch the
server: they travel peer-to-peer (or through your own TURN relay when NAT demands
it). Nothing is recorded, and no payload is written to logs or the database.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time

from fastapi import WebSocket

from .config import settings

log = logging.getLogger("guardianx.media")

ALLOWED_KINDS = {"offer", "answer", "ice", "bye"}
MAX_SIGNAL_BYTES = 64 * 1024


def ice_servers(session_id: str) -> list[dict]:
    """ICE config for one session. TURN credentials are short-lived and per-session."""
    servers: list[dict] = []
    if settings.stun_urls:
        servers.append({"urls": settings.stun_urls})
    if settings.turn_url:
        if settings.turn_secret:
            expires = int(time.time()) + settings.media_ttl_seconds
            username = f"{expires}:{session_id}"
            digest = hmac.new(
                settings.turn_secret.encode(), username.encode(), hashlib.sha1
            ).digest()
            servers.append(
                {
                    "urls": [u.strip() for u in settings.turn_url.split(",") if u.strip()],
                    "username": username,
                    "credential": base64.b64encode(digest).decode(),
                }
            )
        elif settings.turn_username and settings.turn_credential:
            servers.append(
                {
                    "urls": [u.strip() for u in settings.turn_url.split(",") if u.strip()],
                    "username": settings.turn_username,
                    "credential": settings.turn_credential,
                }
            )
    return servers


class SignalHub:
    """One room per media session, keyed by role ("viewer" / "sharer")."""

    def __init__(self) -> None:
        self.rooms: dict[str, dict[str, WebSocket]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def peer_count(self, session_id: str) -> int:
        return len(self.rooms.get(session_id, {}))

    async def join(self, session_id: str, role: str, ws: WebSocket) -> None:
        await ws.accept()
        room = self.rooms.setdefault(session_id, {})
        previous = room.get(role)
        room[role] = ws
        if previous is not None:
            try:
                await previous.close(code=4409, reason="replaced")
            except Exception:  # noqa: BLE001 - a dead socket must not break the join
                pass
        for other_role, socket in list(room.items()):
            if other_role == role:
                continue
            try:
                await socket.send_json({"type": "peer_joined", "role": role})
            except Exception:  # noqa: BLE001
                self.disconnect(session_id, other_role, socket)

    def disconnect(self, session_id: str, role: str, ws: WebSocket) -> None:
        room = self.rooms.get(session_id)
        if not room:
            return
        if room.get(role) is ws:
            room.pop(role, None)
        if not room:
            self.rooms.pop(session_id, None)

    async def relay(self, session_id: str, sender_role: str, message: dict) -> None:
        room = self.rooms.get(session_id) or {}
        for role, socket in list(room.items()):
            if role == sender_role:
                continue
            try:
                await socket.send_text(json.dumps(message))
            except Exception:  # noqa: BLE001
                self.disconnect(session_id, role, socket)

    async def _close(self, session_id: str, reason: str) -> None:
        room = self.rooms.pop(session_id, None) or {}
        for socket in list(room.values()):
            try:
                await socket.close(code=4000, reason=reason)
            except Exception:  # noqa: BLE001
                pass

    async def _notify(self, session_id: str, payload: dict) -> None:
        room = self.rooms.get(session_id) or {}
        for socket in list(room.values()):
            try:
                await socket.send_json(payload)
            except Exception:  # noqa: BLE001
                pass

    def close_session_threadsafe(self, session_id: str, reason: str = "ended") -> None:
        """Safe to call from sync endpoints running in a worker thread."""
        if self.loop is None or session_id not in self.rooms:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._close(session_id, reason), self.loop)
        except RuntimeError:
            log.debug("event loop closed; dropping signalling room")


signal_hub = SignalHub()
