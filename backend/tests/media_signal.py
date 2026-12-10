"""WebRTC signalling test: authorization, SDP/ICE relay and teardown.

    python tests/media_signal.py [base-url]

With no argument it starts its own server on a free port with an empty database.
Requires the `websockets` package (installed with uvicorn[standard]).
"""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.error
import urllib.request
import uuid

import websockets

from harness import start_app, stop_app

BASE = (sys.argv[1] if len(sys.argv) > 1 else "").rstrip("/")
WS_BASE = BASE.replace("http://", "ws://").replace("https://", "wss://")

FAILURES: list[str] = []
CHECKS = 0


def check(condition: bool, label: str) -> None:
    global CHECKS
    CHECKS += 1
    if condition:
        print(f"  ok    {label}")
    else:
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(BASE + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, {"raw": raw.decode(errors="replace")}


async def connect(session_id: str, token: str):
    return await websockets.connect(
        f"{WS_BASE}/v1/media-sessions/{session_id}/ws?token={token}", open_timeout=10
    )


async def next_of_kind(socket, kind: str, timeout: float = 5.0) -> dict:
    """Read until a signalling message of the requested kind arrives."""
    async def _loop():
        while True:
            message = json.loads(await socket.recv())
            if message.get("kind") == kind:
                return message

    return await asyncio.wait_for(_loop(), timeout)


async def expect_closed(socket, timeout: float = 5.0) -> bool:
    try:
        while True:
            await asyncio.wait_for(socket.recv(), timeout)
    except asyncio.TimeoutError:
        return False
    except Exception:  # ConnectionClosed and friends
        return True


async def main() -> int:
    global BASE, WS_BASE
    if BASE:
        return await run()

    app_process, BASE, db_path = start_app()
    WS_BASE = BASE.replace("http://", "ws://")
    try:
        return await run()
    finally:
        stop_app(app_process, db_path)


async def run() -> int:
    print(f"GuardianX media signalling test against {BASE}")

    status, login = call(
        "POST",
        "/v1/auth/register",
        {
            "email": f"media-parent-{uuid.uuid4().hex[:8]}@example.com",
            "password": "media-pass-123",
            "display_name": "Parent",
            "family_name": "Media family",
        },
    )
    if status != 201:
        print(f"  FAIL  account registration ({status}: {login})")
        return 1
    token = login["token"]
    family_id = login["families"][0]["id"]

    status, meta = call("GET", "/v1/meta")
    check(status == 200 and meta.get("media", {}).get("transport") == "webrtc-p2p",
          "meta advertises the WebRTC transport")
    check(meta.get("media", {}).get("recording") is False, "meta states that media is not recorded")

    status, enrollment = call(
        "POST", "/v1/enrollment-tokens", {"family_id": family_id}, token=token
    )
    status, enrolled = call(
        "POST",
        "/v1/devices/enroll",
        {"code": enrollment["code"], "label": "Media test phone", "timezone": "Europe/Warsaw"},
    )
    status, approved = call(
        "POST", f"/v1/devices/enroll/{enrolled['enrollment_id']}/decision", {"decision": "approve"}
    )
    device_token = approved["device_token"]
    device_id = approved["device_id"]

    status, session = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "screen", "purpose": "Signalling test", "duration_minutes": 2},
        token=token,
    )
    check(status == 201 and session["status"] == "WAITING_FOR_DEVICE", "session starts unapproved")
    session_id = session["id"]

    rejected_pending = False
    try:
        pending_socket = await connect(session_id, token)
        await pending_socket.close()
    except Exception:
        rejected_pending = True
    check(rejected_pending, "an unapproved session refuses a signalling channel")

    status, decision = call(
        "POST", f"/v1/media-sessions/{session_id}/decision", {"decision": "approve"}, token=device_token
    )
    check(status == 200 and decision["status"] == "ACTIVE", "device approval activates the session")

    status, ice = call("GET", f"/v1/media-sessions/{session_id}/ice", token=token)
    check(status == 200 and ice["ice_servers"], "ICE servers are issued for the session")
    check(ice.get("recording") is False, "ICE response confirms no recording")

    sharer = await connect(session_id, device_token)
    joined_sharer = json.loads(await sharer.recv())
    check(
        joined_sharer.get("type") == "joined" and joined_sharer.get("role") == "sharer",
        f"device joins as the sharer (got {joined_sharer.get('type')}/{joined_sharer.get('role')})",
    )
    check(bool(joined_sharer.get("ice_servers")), "sharer receives ICE configuration")

    viewer = await connect(session_id, token)
    joined_viewer = json.loads(await viewer.recv())
    check(joined_viewer.get("role") == "viewer", "parent joins as the viewer")

    peer_event = json.loads(await asyncio.wait_for(sharer.recv(), 3))
    check(peer_event.get("type") == "peer_joined", "sharer is told the viewer arrived")

    offer = {"kind": "offer", "type": "offer", "sdp": "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\n"}
    await sharer.send(json.dumps(offer))
    relayed = await next_of_kind(viewer, "offer")
    check(relayed.get("sdp") == offer["sdp"], "offer is relayed to the viewer")

    answer = {"kind": "answer", "type": "answer", "sdp": "v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\n"}
    await viewer.send(json.dumps(answer))
    relayed = await next_of_kind(sharer, "answer")
    check(relayed.get("sdp") == answer["sdp"], "answer is relayed back to the device")

    candidate = {
        "kind": "ice",
        "candidate": {
            "candidate": "candidate:1 1 udp 2122260223 192.168.1.9 51234 typ host",
            "sdpMid": "0",
            "sdpMLineIndex": 0,
        },
    }
    await viewer.send(json.dumps(candidate))
    relayed = await next_of_kind(sharer, "ice")
    check(relayed["candidate"]["candidate"].startswith("candidate:1"),
          "ICE candidate is relayed")

    await sharer.send(json.dumps({"kind": "bogus", "sdp": "ignored"}))
    await sharer.send(json.dumps({"kind": "ice", "candidate": {"candidate": "candidate:2 1 udp 1 10.0.0.1 5000 typ host"}}))
    relayed = await next_of_kind(viewer, "ice")
    check(relayed["candidate"]["candidate"].startswith("candidate:2"),
          "unknown message kinds are ignored, valid ones still flow")

    stranger_email = f"stranger-{uuid.uuid4().hex[:8]}@guardianx.local"
    status, stranger = call("POST", "/v1/auth/register", {"email": stranger_email, "password": "stranger-pass-1"})
    denied = False
    try:
        socket = await connect(session_id, stranger["token"])
        await socket.close()
    except Exception:
        denied = True
    check(denied, "a stranger is refused the signalling channel")

    status, _ = call("GET", f"/v1/media-sessions/{session_id}/ice", token=stranger["token"])
    check(status == 404, "a stranger cannot read ICE credentials for the session")

    status, stopped = call("POST", f"/v1/media-sessions/{session_id}/stop", token=token)
    check(status == 200 and stopped["session"]["status"] == "REVOKED", "parent stops the session")
    check(await expect_closed(viewer), "stopping closes the viewer channel")
    check(await expect_closed(sharer), "stopping closes the device channel")

    # Leave the throwaway family as it was found.
    status, _ = call("DELETE", f"/v1/devices/{device_id}/link", token=token)
    check(status == 200, "the test device is unlinked again")

    status, audit = call("GET", f"/v1/families/{family_id}/audit?limit=50", token=token)
    actions = {event["action"] for event in audit.get("events", [])}
    check("media.channel_opened" in actions, "opening a channel is audited")
    check("media.channel_closed" in actions, "closing a channel is audited")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("Failures:")
        for failure in FAILURES:
            print(f" - {failure}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
