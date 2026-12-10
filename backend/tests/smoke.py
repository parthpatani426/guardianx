"""GuardianX API smoke test - auth, enrollment, telemetry and authorization.

    python tests/smoke.py [base-url]

With no argument it starts its own server on a free port with an empty database, so a
run never reads or changes the data of a real deployment. A URL argument runs the same
checks against an existing server instead.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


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
    print(f"GuardianX smoke test against {BASE}")

    status, health = call("GET", "/health")
    check(status == 200 and health.get("status") == "ok", "health endpoint responds")

    email = f"smoke-{uuid.uuid4().hex[:8]}@guardianx.local"
    password = "smoke-pass-123"
    status, registered = call(
        "POST",
        "/v1/auth/register",
        {"email": email, "password": password, "family_name": "Smoke family"},
    )
    check(status == 201 and "token" in registered, "a new account can register")
    family_id = (registered.get("families") or [{}])[0].get("id", "")
    check(bool(family_id), "registration creates the family")

    status, login = call("POST", "/v1/auth/login", {"email": email, "password": password})
    check(status == 200 and "token" in login, "the account can sign in with its password")
    token = login.get("token", "")

    status, bad = call("POST", "/v1/auth/login", {"email": email, "password": "wrong-pass"})
    check(status == 401, "wrong password is rejected")

    status, dashboard = call("GET", f"/v1/families/{family_id}/dashboard", token=token)
    check(
        status == 200 and dashboard.get("devices") == [],
        "a new family starts empty and the dashboard says so",
    )

    # ---- enrollment: one-time code, device-side approval, credential issue
    status, enrollment = call(
        "POST", "/v1/enrollment-tokens", {"family_id": family_id}, token=token
    )
    check(status == 201 and enrollment.get("code"), "parent can mint a pairing code")
    secret = enrollment.get("code", "")

    status, review_pre = call("GET", f"/v1/devices/enroll/{uuid.uuid4()}")
    check(status == 404, "unknown enrollment id is a 404")

    status, enrolled = call(
        "POST",
        "/v1/devices/enroll",
        {
            "code": secret,
            "model": "Pixel 8a",
            "os_version": "Android 15",
            "label": "Test phone",
            "timezone": "Europe/Warsaw",
        },
    )
    check(status == 201 and enrolled.get("enrollment_id"), "companion can redeem the code")
    enrollment_id = enrolled.get("enrollment_id", "")
    test_device = enrolled.get("device_id", "")

    status, review = call("GET", f"/v1/devices/enroll/{enrollment_id}")
    check(
        status == 200 and review.get("status") == "pending",
        "companion review shows a pending link with a masked family name",
    )
    check("*" in (review.get("family_name") or ""), "family name is masked before approval")

    status, reused = call(
        "POST", "/v1/devices/enroll", {"code": secret, "label": "Replay"}
    )
    check(status == 409, "reusing the code before approval is rejected")

    status, approved = call(
        "POST", f"/v1/devices/enroll/{enrollment_id}/decision", {"decision": "approve"}
    )
    check(status == 200 and approved.get("device_token"), "device approval issues a device token")
    device_token = approved.get("device_token", "")

    status, replay = call("POST", f"/v1/devices/enroll/{enrollment_id}/decision", {"decision": "approve"})
    check(status == 409, "token replay after approval is rejected")

    status, replay_code = call("POST", "/v1/devices/enroll", {"code": secret, "label": "Replay"})
    check(status == 409, "one-time code cannot enroll twice")

    status, me_device = call("GET", "/v1/device/me", token=device_token)
    check(status == 200 and me_device.get("device", {}).get("id") == test_device, "device token identifies the device")

    # ---- cross-family isolation
    other_email = f"intruder-{uuid.uuid4().hex[:8]}@guardianx.local"
    status, other = call(
        "POST", "/v1/auth/register", {"email": other_email, "password": "another-pass-1"}
    )
    check(status == 201, "second account can register")
    other_token = other.get("token", "")
    status, denied = call("GET", f"/v1/devices/{test_device}", token=other_token)
    check(status == 404, "a stranger cannot read another family's device")
    status, denied = call("DELETE", f"/v1/devices/{test_device}/link", token=other_token)
    check(status == 404, "a stranger cannot revoke another family's device")

    # ---- consent gates
    status, blocked = call("POST", "/v1/locations", {"points": [{"latitude": 52.2, "longitude": 21.0}]}, token=device_token)
    check(status == 403, "location upload fails closed without consent")
    for category in ("location", "usage", "notifications"):
        status, _ = call("POST", "/v1/consents", {"category": category, "granted": True}, token=device_token)
        check(status == 200, f"companion can grant {category} consent")

    status, _ = call(
        "POST",
        "/v1/device/heartbeat",
        {"battery_pct": 64, "charging": True, "connectivity": "wifi", "storage_free_mb": 1200},
        token=device_token,
    )
    check(status == 200, "heartbeat accepted")

    # ---- geofence state machine: outside -> inside with dwell
    fence_center = (52.2300, 21.0100)
    status, fence = call(
        "POST",
        "/v1/geofences",
        {
            "family_id": family_id,
            "name": "Smoke fence",
            "center_lat": fence_center[0],
            "center_lon": fence_center[1],
            "radius_m": 100,
        },
        token=token,
    )
    check(status == 201, "geofence created")
    fence_id = fence.get("id", "")

    t0 = datetime.now(timezone.utc) - timedelta(minutes=8)
    far = (fence_center[0] + 0.01, fence_center[1])
    points = [
        {"latitude": far[0], "longitude": far[1], "accuracy_m": 10, "captured_at": iso(t0), "event_id": "smoke-1"},
        {"latitude": far[0], "longitude": far[1], "accuracy_m": 10, "captured_at": iso(t0 + timedelta(seconds=120)), "event_id": "smoke-2"},
        {"latitude": fence_center[0], "longitude": fence_center[1], "accuracy_m": 8, "captured_at": iso(t0 + timedelta(seconds=240)), "event_id": "smoke-3"},
        {"latitude": fence_center[0], "longitude": fence_center[1], "accuracy_m": 8, "captured_at": iso(t0 + timedelta(seconds=360)), "event_id": "smoke-4"},
    ]
    status, uploaded = call("POST", "/v1/locations", {"points": points}, token=device_token)
    check(status == 200 and uploaded.get("accepted") == 4, "location batch accepted")
    # Ingestion evaluates every enabled fence in the family, so look only at the fence
    # created above instead of assuming it is the only place that exists.
    events = [
        event for event in (uploaded.get("geofence_events") or [])
        if event.get("geofence_id") == fence_id
    ]
    check(
        len(events) == 1 and events[0].get("type") == "INSIDE",
        "dwell confirms a single ENTER transition",
    )
    status, duplicate = call(
        "POST",
        "/v1/locations",
        {"points": [{"latitude": fence_center[0], "longitude": fence_center[1], "accuracy_m": 8, "captured_at": iso(t0 + timedelta(seconds=420)), "event_id": "smoke-5"}]},
        token=device_token,
    )
    check(
        not [
            event for event in (duplicate.get("geofence_events") or [])
            if event.get("geofence_id") == fence_id
        ],
        "no duplicate alert while parked inside the fence",
    )
    status, replay_points = call(
        "POST",
        "/v1/locations",
        {"points": points[:1]},
        token=device_token,
    )
    check(replay_points.get("accepted") == 0, "duplicate event ids are deduplicated")
    status, invalid = call(
        "POST",
        "/v1/locations",
        {"points": [{"latitude": 123, "longitude": 21.0, "accuracy_m": 5, "captured_at": iso(t0)}]},
        token=device_token,
    )
    check(len(invalid.get("rejected", [])) == 1, "impossible coordinates are rejected")

    status, route = call("GET", f"/v1/devices/{test_device}/locations", token=token)
    check(
        status == 200 and len(route.get("points", [])) >= 4,
        "route history returns the points the device uploaded",
    )
    check(route.get("distance_m", 0) > 100, "route distance is computed")
    check(
        any(f["name"] == "Smoke fence" for f in route.get("geofences", [])),
        "geofences are included in the map payload",
    )

    # The fence is deleted again so the rest of the run sees a clean family.
    status, _ = call("DELETE", f"/v1/geofences/{fence_id}", token=token)
    check(status == 200, "the test fence is removed again")

    # ---- usage aggregation across midnight
    local_tz = ZoneInfo("Europe/Warsaw")
    now_local = datetime.now(local_tz)
    midnight_local = datetime.combine(now_local.date(), datetime.min.time(), tzinfo=local_tz)
    start = midnight_local - timedelta(minutes=30)  # 23:30 previous day
    end = midnight_local + timedelta(minutes=45)    # 00:45 today
    status, agg = call(
        "POST",
        "/v1/device/usage/events",
        {
            "events": [
                {"package": "com.example.video", "type": "foreground", "at": iso(start)},
                {"package": "com.example.video", "type": "background", "at": iso(end)},
            ]
        },
        token=device_token,
    )
    check(status == 200 and agg.get("closed_intervals") == 1, "usage interval is paired")
    check(agg.get("seconds_recorded") == 75 * 60, "usage seconds total is correct")

    status, usage_new = call("GET", f"/v1/devices/{test_device}/usage", token=token)
    today_row = next((a for a in usage_new.get("apps", []) if a["package_name"] == "com.example.video"), None)
    check(today_row is not None and today_row["seconds"] == 45 * 60, "midnight split attributes 45 min to today")
    yesterday = (now_local.date() - timedelta(days=1)).isoformat()
    status, usage_prev = call("GET", f"/v1/devices/{test_device}/usage?day={yesterday}", token=token)
    prev_row = next((a for a in usage_prev.get("apps", []) if a["package_name"] == "com.example.video"), None)
    check(prev_row is not None and prev_row["seconds"] == 30 * 60, "midnight split attributes 30 min to yesterday")
    check(len(usage_new.get("trend", [])) == 7, "usage trend covers 7 days")
    check(bool(usage_new.get("apps")), "usage summary lists the uploaded apps")

    # ---- policies: versioning, ack, evaluator
    status, policy = call(
        "PUT",
        f"/v1/devices/{test_device}/policies/screen_time",
        {
            "config": {
                "enabled": True,
                "daily_limit_minutes": 60,
                "bedtime": {"enabled": True, "start": "21:30", "end": "07:00"},
                "app_limits": {"com.example.video": {"enabled": True, "daily_minutes": 40}},
            }
        },
        token=token,
    )
    check(status == 200 and policy.get("version") == 2, "policy update bumps the version")

    status, policies = call("GET", "/v1/device/policies", token=device_token)
    check(status == 200 and policies.get("policies"), "companion receives policies")
    policy_id = policy.get("id")
    status, ack = call(
        "POST", f"/v1/device/policies/{policy_id}/ack", {"applied_version": 2}, token=device_token
    )
    check(status == 200, "companion acknowledges the policy version")
    status, parent_policies = call("GET", f"/v1/devices/{test_device}/policies", token=token)
    acked = next(p for p in parent_policies["policies"] if p["id"] == policy_id)
    check(acked.get("acknowledged_version") == 2, "acknowledgement is visible to the parent")

    late_local = datetime.combine(now_local.date(), datetime.min.time().replace(hour=23), tzinfo=local_tz)
    status, decision = call(
        "GET",
        f"/v1/devices/{test_device}/screen-time/evaluate?package=com.example.video&at={iso(late_local)}",
        token=token,
    )
    check(status == 200 and decision.get("decision") == "RECOMMEND_BLOCK", "bedtime blocks app use")
    check(
        any(r["code"] == "bedtime" for r in decision.get("reasons", [])),
        "block reason is explained",
    )
    check(
        decision.get("enforcement") == "policy_recommendation",
        "enforcement level is reported honestly",
    )
    day_at = datetime.combine(now_local.date(), datetime.min.time().replace(hour=15), tzinfo=local_tz)
    status, allowed = call(
        "GET",
        f"/v1/devices/{test_device}/screen-time/evaluate?package=com.android.dialer&at={iso(day_at)}",
        token=token,
    )
    check(allowed.get("decision") == "ALLOW", "essential apps stay allowed")

    # ---- notifications: metadata-only by default
    status, notes = call(
        "POST",
        "/v1/device/notifications",
        {"items": [{"package": "com.example.chat", "category": "msg", "title": "Secret text", "posted_at": iso(t0)}]},
        token=device_token,
    )
    check(status == 200 and notes.get("stored") == 1, "notification metadata is accepted")
    status, policies = call("GET", f"/v1/devices/{test_device}/activity", token=token)
    check(
        all("Secret text" not in (item.get("title") or "") for item in policies.get("activity", [])),
        "notification content is not stored in metadata-only mode",
    )

    # ---- media session lifecycle
    status, session = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": test_device, "type": "screen", "purpose": "Check homework", "duration_minutes": 5},
        token=token,
    )
    check(status == 201 and session.get("status") == "WAITING_FOR_DEVICE", "parent requests a visible session")
    session_id = session.get("id", "")

    status, pending = call("GET", "/v1/device/session-requests", token=device_token)
    check(status == 200 and pending.get("sessions"), "companion sees the pending request")

    status, second = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": test_device, "type": "screen", "duration_minutes": 5},
        token=token,
    )
    check(status == 409, "a second concurrent session is refused")

    status, decision = call(
        "POST", f"/v1/media-sessions/{session_id}/decision", {"decision": "approve"}, token=device_token
    )
    check(status == 200 and decision.get("status") == "ACTIVE", "companion approval activates the session")

    status, stop = call("POST", f"/v1/media-sessions/{session_id}/stop", token=token)
    check(status == 200 and stop.get("session", {}).get("status") == "REVOKED", "parent can stop the session")

    status, denied = call(
        "POST",
        "/v1/media-sessions",
        {"device_id": test_device, "type": "camera_front", "duration_minutes": 2},
        token=token,
    )
    status, decision = call(
        "POST",
        f"/v1/media-sessions/{denied['id']}/decision",
        {"decision": "deny", "reason": "not now"},
        token=device_token,
    )
    check(decision.get("status") == "DENIED", "companion can deny a session")
    status, stop_denied = call("POST", f"/v1/media-sessions/{denied['id']}/stop", token=token)
    check(stop_denied.get("session", {}).get("status") == "DENIED", "terminal sessions are not restartable")

    # ---- audit trail
    status, audit = call("GET", f"/v1/families/{family_id}/audit?limit=200", token=token)
    actions = {event["action"] for event in audit.get("events", [])}
    check({"enrollment.approved", "session.requested", "policy.updated"} <= actions, "audit trail records sensitive actions")

    # ---- revocation blocks the device immediately
    status, _ = call("DELETE", f"/v1/devices/{test_device}/link", token=token)
    check(status == 200, "parent can revoke the device link")
    status, blocked = call("GET", "/v1/device/me", token=device_token)
    check(status in (401, 403), "revoked device credentials stop working")

    # ---- data export
    status, export = call("GET", f"/v1/families/{family_id}/export", token=token)
    check(status == 200 and "devices" in export, "family data export works")

    # ---- deletion path with a real device attached (FK safety)
    status, second_family = call(
        "POST", "/v1/families", {"name": f"Temp {uuid.uuid4().hex[:6]}"}, token=other_token
    )
    check(status == 201, "second family can be created")
    status, second_code = call(
        "POST", "/v1/enrollment-tokens", {"family_id": second_family["id"]}, token=other_token
    )
    status, second_enroll = call(
        "POST", "/v1/devices/enroll", {"code": second_code["code"], "label": "Temp phone"}
    )
    status, second_approved = call(
        "POST", f"/v1/devices/enroll/{second_enroll['enrollment_id']}/decision", {"decision": "approve"}
    )
    check(status == 200 and second_approved.get("device_token"), "second family can pair a device")
    status, refused = call(
        "DELETE", f"/v1/families/{family_id}/data?confirm={family_id}", token=other_token
    )
    check(status == 404, "another family's data cannot be deleted")
    status, wrong_confirm = call(
        "DELETE", f"/v1/families/{second_family['id']}/data?confirm=nope", token=other_token
    )
    check(status == 422, "deletion requires the exact family name")
    status, deleted = call(
        "DELETE",
        f"/v1/families/{second_family['id']}/data?confirm={urllib.parse.quote(second_family['name'])}",
        token=other_token,
    )
    check(status == 200, "family owner can delete stored data")
    status, after_delete = call("GET", f"/v1/families/{second_family['id']}/dashboard", token=other_token)
    check(after_delete.get("devices") == [], "devices are gone after deletion")

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("Failures:")
        for failure in FAILURES:
            print(f" - {failure}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
