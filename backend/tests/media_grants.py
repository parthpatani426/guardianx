"""Standing access ("approve once") end-to-end checks.

    python tests/media_grants.py [base-url]

With no argument it starts its own server on a free port with an empty database.

Covers the change from "approve every single request" to "approve a capability once,
bounded and revocable", including the consent gate, both revocation paths, session
teardown and the audit trail.
"""
from __future__ import annotations

import json
import sys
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
    print(f"GuardianX standing-access test against {BASE}")

    status, login = call(
        "POST",
        "/v1/auth/register",
        {
            "email": f"grant-parent-{uuid.uuid4().hex[:8]}@example.com",
            "password": "grant-pass-123",
            "display_name": "Parent",
            "family_name": "Grant family",
        },
    )
    if status != 201:
        print(f"  FAIL  account registration ({status}: {login})")
        return 1
    token = login["token"]
    family_id = login["families"][0]["id"]

    status, meta = call("GET", "/v1/meta")
    standing = meta.get("media", {}).get("standing_access", {})
    check(status == 200 and standing.get("supported") is True, "meta advertises standing access")
    check(
        standing.get("requires_android_system_consent") == ["screen"],
        "meta is explicit that screen still needs Android's own consent dialog",
    )

    status, enrollment = call("POST", "/v1/enrollment-tokens", {"family_id": family_id}, token=token)
    status, enrolled = call(
        "POST",
        "/v1/devices/enroll",
        {"code": enrollment["code"], "label": "Standing access phone", "timezone": "Europe/Warsaw"},
    )
    status, approved = call(
        "POST", f"/v1/devices/enroll/{enrolled['enrollment_id']}/decision", {"decision": "approve"}
    )
    device_token = approved.get("device_token")
    device_id = approved.get("device_id")
    check(bool(device_token) and bool(device_id), "a test phone enrolled with device credentials")
    if not device_token:
        return 1

    # ---- without standing access a request still needs the phone's approval
    status, first = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "screen", "purpose": "before grant", "duration_minutes": 2},
        token=token,
    )
    check(
        status == 201 and first.get("status") == "WAITING_FOR_DEVICE" and not first.get("auto_approved"),
        "without standing access the parent still has to ask",
    )
    call("POST", f"/v1/media-sessions/{first['id']}/stop", token=token)

    # ---- the phone grants standing access
    status, grant = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "screen", "hours": 1, "max_session_seconds": 120},
        token=device_token,
    )
    check(status == 403, "a grant cannot exist while that consent switch is off")

    call("POST", "/v1/consents", {"category": "screen", "granted": True}, token=device_token)
    status, grant = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "screen", "hours": 1, "max_session_seconds": 120},
        token=device_token,
    )
    check(
        status == 200 and grant.get("active") is True and grant.get("expires_at"),
        "the phone can grant screen access for a bounded window",
    )

    status, listing = call("GET", f"/v1/devices/{device_id}/media-grants", token=token)
    check(
        status == 200 and any(g["capability"] == "screen" and g["active"] for g in listing["grants"]),
        "the guardian console can see the standing grant",
    )

    # ---- a request now starts immediately
    status, auto = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "screen", "purpose": "after grant", "duration_minutes": 10},
        token=token,
    )
    check(
        status == 201 and auto.get("status") == "ACTIVE" and auto.get("auto_approved") is True,
        "a covered request is approved without asking the phone again",
    )
    check(auto.get("max_duration_s") == 120, "the grant's per-session cap overrides a longer request")

    status, pending = call("GET", "/v1/device/session-requests", token=device_token)
    check(
        status == 200 and any(s["id"] == auto["id"] and s["status"] == "ACTIVE" for s in pending["sessions"]),
        "the phone is told the session is live",
    )

    status, again = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "screen", "purpose": "second", "duration_minutes": 2},
        token=token,
    )
    check(status == 409, "only one live session per device")

    # ---- a guardian can take it back
    status, revoked = call(
        "DELETE", f"/v1/devices/{device_id}/media-grants/screen", token=token
    )
    check(status == 200 and revoked["grant"]["status"] == "revoked", "a guardian can revoke standing access")
    check(
        auto["id"] in revoked.get("closed_sessions", []),
        "revoking standing access ends the live session that used it",
    )
    status, closed = call("GET", f"/v1/media-sessions/{auto['id']}", token=token)
    check(status == 200 and closed["status"] in ("REVOKED", "STOPPED", "EXPIRED"),
          "the ended session is visible as ended")

    status, after = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "screen", "purpose": "after revoke", "duration_minutes": 2},
        token=token,
    )
    check(
        status == 201 and after["status"] == "WAITING_FOR_DEVICE",
        "requests need approval again once the grant is revoked",
    )
    call("POST", f"/v1/media-sessions/{after['id']}/stop", token=token)

    # ---- the phone can take it back too
    status, grant = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "camera", "hours": 0, "max_session_seconds": 90},
        token=device_token,
    )
    check(status == 403, "camera needs its own consent switch on first")
    call("POST", "/v1/consents", {"category": "camera", "granted": True}, token=device_token)
    status, grant = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "camera", "hours": 0, "max_session_seconds": 90},
        token=device_token,
    )
    check(
        status == 200 and grant.get("until_revoked") is True,
        "the phone can grant camera access until it switches it off",
    )

    status, camera = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "camera_rear", "purpose": "camera", "duration_minutes": 5},
        token=token,
    )
    check(
        status == 201 and camera["status"] == "ACTIVE" and camera["auto_approved"],
        "a rear-camera request is covered by the camera grant",
    )
    status, cleared = call("DELETE", "/v1/device/media-grants/camera", token=device_token)
    check(status == 200 and cleared["grant"]["status"] == "revoked", "the phone can switch it off itself")

    # ---- turning the consent switch off makes a live grant inert
    call("POST", "/v1/consents", {"category": "microphone", "granted": True}, token=device_token)
    status, mic = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "microphone", "hours": 0, "max_session_seconds": 60},
        token=device_token,
    )
    check(status == 200 and mic["active"], "microphone standing access can be granted")
    call("POST", "/v1/consents", {"category": "microphone", "granted": False}, token=device_token)
    status, listing = call("GET", f"/v1/devices/{device_id}/media-grants", token=token)
    mic_rows = [g for g in listing["grants"] if g["capability"] == "microphone"]
    check(
        bool(mic_rows) and mic_rows[0]["active"] is False and mic_rows[0]["consent_on"] is False,
        "switching the device consent off disables the standing grant immediately",
    )
    status, blocked = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "microphone", "purpose": "blocked", "duration_minutes": 2},
        token=token,
    )
    check(
        status == 201 and blocked["status"] == "WAITING_FOR_DEVICE",
        "no live session starts while the microphone switch is off",
    )
    call("POST", f"/v1/media-sessions/{blocked['id']}/stop", token=token)

    # ---- "approve and stop asking" from the decision screen
    status, request = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": device_id, "type": "camera_front", "purpose": "remember me", "duration_minutes": 3},
        token=token,
    )
    check(status == 201 and request["status"] == "WAITING_FOR_DEVICE", "a fresh request is pending")
    status, decided = call(
        "POST",
        f"/v1/media-sessions/{request['id']}/decision",
        {"decision": "approve", "remember_hours": 4},
        token=device_token,
    )
    check(status == 200 and decided["status"] == "ACTIVE", "approving with 'remember' activates the session")
    status, listing = call("GET", f"/v1/devices/{device_id}/media-grants", token=token)
    camera_rows = [g for g in listing["grants"] if g["capability"] == "camera"]
    check(
        bool(camera_rows) and camera_rows[0]["active"],
        "approving with 'remember' created standing camera access",
    )
    call("POST", f"/v1/media-sessions/{request['id']}/stop", token=token)

    # ---- validation and audit
    status, _ = call(
        "POST", "/v1/device/media-grants", {"capability": "nfc", "hours": 1}, token=device_token
    )
    check(status == 422, "an unknown capability is rejected")
    status, _ = call(
        "POST", "/v1/device/media-grants", {"capability": "screen", "hours": 999}, token=device_token
    )
    check(status == 422, "an unbounded grant window is rejected")
    status, _ = call("DELETE", "/v1/devices/{0}/media-grants/screen".format(device_id), token=token)
    check(status in (200, 404), "revoking an absent grant is handled safely")

    status, audit = call("GET", f"/v1/families/{family_id}/audit?limit=200", token=token)
    actions = {event["action"] for event in audit.get("events", [])}
    check("media.grant.created" in actions, "grant creation is audited")
    check("media.grant.revoked" in actions, "grant revocation is audited")
    check("session.auto_approved" in actions, "an auto-approved session is audited")

    status, strangers = call("POST", "/v1/auth/register", {
        "email": f"grant-stranger-{uuid.uuid4().hex[:8]}@example.com",
        "password": "stranger-pass-1",
        "display_name": "Stranger",
        "family_name": "Other family",
    })
    stranger_token = strangers["token"]
    status, _ = call("GET", f"/v1/devices/{device_id}/media-grants", token=stranger_token)
    check(status == 404, "another family cannot read this device's standing access")
    status, _ = call(
        "DELETE", f"/v1/devices/{device_id}/media-grants/camera", token=stranger_token
    )
    check(status == 404, "another family cannot revoke this device's standing access")
    status, _ = call(
        "POST",
        "/v1/device/media-grants",
        {"capability": "screen", "hours": 1},
        token=stranger_token,
    )
    check(status == 401, "a user token cannot grant device standing access")

    # Leave the throwaway family as it was found.
    status, _ = call("DELETE", f"/v1/devices/{device_id}/link", token=token)
    check(status == 200, "the test device is unlinked again")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("Failed:")
        for label in FAILURES:
            print(f"  - {label}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
