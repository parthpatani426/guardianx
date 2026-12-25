"""Real-time monitoring test - live board, sockets, check-ins and event replay.

    cd backend && ../.venv/Scripts/python.exe tests/live.py

Starts its own server on a free port with an empty database, like every other suite.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid

from harness import start_app, stop_app

BASE = (sys.argv[1] if len(sys.argv) > 1 else "").rstrip("/")
FAILURES: list[str] = []
CHECKS = 0


def check(condition: bool, label: str) -> None:
    global CHECKS
    CHECKS += 1
    if not condition:
        FAILURES.append(label)
        print(f"  FAIL  {label}")
    else:
        print(f"  ok    {label}")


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


def ws_url(path: str) -> str:
    return BASE.replace("http://", "ws://", 1) + path


def wait_for_type(socket, wanted: str, timeout: float = 12.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        left = max(0.1, deadline - time.time())
        try:
            raw = socket.recv(timeout=left)
        except TimeoutError:
            return None
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if message.get("type") == wanted:
            return message
    return None


def main() -> int:
    global BASE
    if BASE:
        return run()
    app_process, BASE, db_path = start_app()
    try:
        return run()
    finally:
        stop_app(app_process, db_path)


def run() -> int:
    from websockets.sync.client import connect

    print(f"GuardianX real-time test against {BASE}")

    status, health = call("GET", "/health")
    check(
        status == 200 and health.get("database", {}).get("ok") is True,
        "health checks the database with a real query",
    )
    status, meta = call("GET", "/v1/meta")
    check(
        status == 200 and meta.get("realtime", {}).get("device_socket") == "/v1/device/ws",
        "meta advertises the realtime routes",
    )

    email = f"live-{uuid.uuid4().hex[:8]}@guardianx.local"
    password = "live-pass-123"
    status, registered = call(
        "POST",
        "/v1/auth/register",
        {"email": email, "password": password, "family_name": "Live family"},
    )
    check(status == 201, "a parent account registers")
    family_id = (registered.get("families") or [{}])[0].get("id", "")
    token = registered.get("token", "")

    status, enrollment = call(
        "POST", "/v1/enrollment-tokens", {"family_id": family_id}, token=token
    )
    check(
        status == 201
        and str(enrollment.get("qr_svg", "")).startswith("data:image/svg+xml")
        and f"code={enrollment.get('code', '')}" in enrollment.get("connect_url", ""),
        "the pairing code comes with a QR picture and a companion link",
    )
    status, pairing = call(
        "GET", f"/v1/enrollment-tokens/{enrollment.get('id')}", token=token
    )
    check(
        status == 200 and pairing.get("status") == "waiting",
        "the pairing screen follows a fresh code",
    )
    status, enrolled = call(
        "POST",
        "/v1/devices/enroll",
        {"code": enrollment.get("code", ""), "label": "Live phone", "timezone": "UTC"},
    )
    check(status == 201, "a phone can start pairing")
    status, pairing = call(
        "GET", f"/v1/enrollment-tokens/{enrollment.get('id')}", token=token
    )
    check(
        pairing.get("status") == "phone_joined",
        "the pairing screen sees the phone open the code",
    )
    status, approved = call(
        "POST",
        f"/v1/devices/enroll/{enrolled.get('enrollment_id')}/decision",
        {"decision": "approve"},
    )
    device_token = approved.get("device_token", "")
    device_id = approved.get("device_id", "")
    check(status == 200 and bool(device_token), "the phone finishes pairing")
    status, pairing = call(
        "GET", f"/v1/enrollment-tokens/{enrollment.get('id')}", token=token
    )
    check(
        pairing.get("status") == "linked" and (pairing.get("device") or {}).get("id") == device_id,
        "the pairing screen sees the finished link",
    )

    status, live = call("GET", f"/v1/families/{family_id}/live", token=token)
    row = (live.get("devices") or [{}])[0] if status == 200 else {}
    check(
        status == 200 and row.get("id") == device_id,
        "the live board lists the linked phone",
    )
    check(
        row.get("presence", {}).get("online") is True,
        "the live board counts a fresh phone as online",
    )
    check(
        status == 200 and isinstance(live.get("members"), list) and live["members"],
        "the live board shows the family members",
    )

    # --- live tracking: the child phone reports a position, the parent map gets it
    status, denied = call(
        "POST",
        "/v1/locations",
        {"points": [{"latitude": 19.076, "longitude": 72.8777, "accuracy_m": 12}]},
        token=device_token,
    )
    check(status == 403, "a position is refused until the phone allows location")

    status, _ = call(
        "POST", "/v1/consents", {"category": "location", "granted": True}, token=device_token
    )
    check(status == 200, "the phone can allow location sharing")

    captured = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status, upload = call(
        "POST",
        "/v1/locations",
        {
            "points": [
                {
                    "latitude": 19.076,
                    "longitude": 72.8777,
                    "accuracy_m": 12,
                    "captured_at": captured,
                    "event_id": "fix-1",
                }
            ]
        },
        token=device_token,
    )
    check(status == 200 and upload.get("accepted") == 1, "a position fix is accepted")

    status, live = call("GET", f"/v1/families/{family_id}/live", token=token)
    latest = ((live.get("devices") or [{}])[0]).get("latest_location") or {}
    check(
        status == 200 and abs(latest.get("lat", 0) - 19.076) < 1e-6,
        "the live board shows where the child phone is",
    )

    status, route = call("GET", f"/v1/devices/{device_id}/locations?days=1", token=token)
    first = (route.get("points") or [{}])[0]
    check(
        status == 200 and abs(first.get("lon", 0) - 72.8777) < 1e-6,
        "the map route includes the new point",
    )

    family_socket = connect(ws_url(f"/v1/ws?token={token}&family_id={family_id}"))
    check(wait_for_type(family_socket, "ready") is not None, "the console socket opens")
    device_socket = connect(ws_url(f"/v1/device/ws?token={device_token}"))
    check(wait_for_type(device_socket, "ready") is not None, "the device socket opens")
    check(
        wait_for_type(family_socket, "presence") is not None,
        "the console learns that the phone connected",
    )

    status, combined = call(
        "POST",
        "/v1/media-sessions",
        {
            "device_id": device_id,
            "type": "camera_rear_mic",
            "purpose": "Hear the room",
            "duration_minutes": 2,
        },
        token=token,
    )
    check(
        status == 201
        and combined.get("type") == "camera_rear_mic"
        and combined.get("status") == "WAITING_FOR_DEVICE",
        "a camera-with-sound session is accepted and asks the phone",
    )
    check(
        wait_for_type(device_socket, "session_request") is not None,
        "the phone gets the combined request on its socket",
    )

    status, requested = call(
        "POST",
        f"/v1/devices/{device_id}/check-ins",
        {"prompt": "Where are you?", "minutes": 30},
        token=token,
    )
    check(
        status == 201 and requested.get("status") == "open",
        "a parent can ask for a check-in",
    )
    check(
        wait_for_type(device_socket, "check_in_request") is not None,
        "the phone gets the question on its socket",
    )
    check(
        wait_for_type(family_socket, "check_in_request") is not None,
        "the console also sees the question it sent",
    )

    status, companion = call("GET", "/v1/device/check-ins", token=device_token)
    check(
        status == 200 and len(companion.get("open") or []) == 1,
        "the phone lists its open question",
    )

    status, answered = call(
        "POST",
        "/v1/device/check-ins",
        {
            "request_id": requested.get("id"),
            "message": "At school, leaving at four",
            "latitude": 19.0760,
            "longitude": 72.8777,
            "accuracy_m": 12,
        },
        token=device_token,
    )
    check(
        status == 201 and answered.get("status") == "answered",
        "the phone answers the question",
    )
    check(
        (answered.get("location") or {}).get("lat") == 19.076,
        "the answer keeps the position the phone chose to share",
    )
    check(
        wait_for_type(family_socket, "check_in") is not None,
        "the console gets the answer at once",
    )

    status, history = call("GET", f"/v1/devices/{device_id}/check-ins", token=token)
    check(
        status == 200 and (history.get("check_ins") or [{}])[0].get("status") == "answered",
        "the parent can read the check-in history",
    )

    status, live = call("GET", f"/v1/families/{family_id}/live", token=token)
    check(live.get("open_check_ins") == [], "the live board shows no open question")

    status, activity = call("GET", f"/v1/devices/{device_id}/activity", token=token)
    kinds = [item.get("kind") for item in activity.get("activity") or []]
    check("check_in" in kinds, "check-ins appear in the activity feed")

    status, replay = call("GET", f"/v1/families/{family_id}/events?limit=50", token=token)
    actions = [event.get("action") for event in replay.get("events") or []]
    check(
        status == 200 and "check_in.requested" in actions and "check_in.answered" in actions,
        "the replay feed returns what happened",
    )
    cursor = replay.get("cursor")
    status, newer = call(
        "GET", f"/v1/families/{family_id}/events?limit=50&since={cursor}", token=token
    )
    check(
        status == 200 and newer.get("events") == [],
        "a cursor returns only newer events",
    )

    status, own = call("POST", "/v1/device/check-ins", {"message": "Home"}, token=device_token)
    check(
        status == 201 and own.get("requested_by") is None,
        "a phone can start its own check-in",
    )
    status, bad = call(
        "POST", "/v1/device/check-ins", {"request_id": str(uuid.uuid4()), "message": "x"},
        token=device_token,
    )
    check(status == 404, "an unknown check-in id is a 404")

    status, other = call(
        "POST",
        "/v1/auth/register",
        {
            "email": f"stranger-{uuid.uuid4().hex[:8]}@guardianx.local",
            "password": "stranger-pass-123",
            "family_name": "Other family",
        },
    )
    stranger_token = other.get("token", "")
    status, _ = call(
        "POST",
        f"/v1/devices/{device_id}/check-ins",
        {"prompt": "Where?", "minutes": 30},
        token=stranger_token,
    )
    check(status == 404, "another family cannot ask this phone anything")

    status, presence = call(
        "POST", f"/v1/devices/{device_id}/presence", token=token
    )
    check(
        status == 200 and presence.get("socket_open") is True,
        "the console sees that the phone socket is open",
    )

    device_socket.close()
    time.sleep(0.6)
    status, presence = call("POST", f"/v1/devices/{device_id}/presence", token=token)
    check(
        status == 200 and presence.get("socket_open") is False,
        "closing the phone socket is detected",
    )
    family_socket.close()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} of {CHECKS} checks failed:")
        for label in FAILURES:
            print(f" - {label}")
        return 1
    print(f"All {CHECKS} checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
