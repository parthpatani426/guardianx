"""Family-scoped websocket fan-out. REST stays the source of truth."""
from __future__ import annotations

import asyncio
import logging

from fastapi import WebSocket

log = logging.getLogger("guardianx.events")


class Hub:
    def __init__(self) -> None:
        self._clients: dict[str, set[WebSocket]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    async def connect(self, family_id: str, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.setdefault(family_id, set()).add(ws)

    def disconnect(self, family_id: str, ws: WebSocket) -> None:
        clients = self._clients.get(family_id)
        if clients:
            clients.discard(ws)
            if not clients:
                self._clients.pop(family_id, None)

    def client_count(self, family_id: str) -> int:
        return len(self._clients.get(family_id, ()))

    async def _broadcast(self, family_id: str, message: dict) -> None:
        for ws in list(self._clients.get(family_id, ())):
            try:
                await ws.send_json(message)
            except Exception:  # noqa: BLE001 - a dead socket must not break the fan-out
                self.disconnect(family_id, ws)

    def publish(self, family_id: str, message: dict) -> None:
        """Safe to call from sync request handlers running in a worker thread."""
        if not family_id or self.loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(family_id, message), self.loop)
        except RuntimeError:
            log.debug("event loop closed; dropping realtime event")


hub = Hub()
# The same fan-out, keyed by device id, so a phone learns about a request at once
# instead of waiting for its next poll.
device_hub = Hub()


def notify_device(device_id: str, message: dict) -> None:
    """Send one event to the phone's open socket. No socket means the phone polls."""
    if not device_id or device_hub.loop is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(
            device_hub._broadcast(device_id, message), device_hub.loop
        )
    except RuntimeError:
        log.debug("event loop closed; dropping device event")
