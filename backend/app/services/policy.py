"""Policy defaults and the screen-time evaluator (spec 8.6).

The evaluator returns a RECOMMENDATION. Enforcement is only possible on devices
enrolled for Android management modes, which is reported separately as
`enforcement` so the UI never pretends a blocker exists when it does not.
"""
from __future__ import annotations

from datetime import datetime, time

ESSENTIAL_PACKAGES = [
    "com.android.dialer",
    "com.google.android.dialer",
    "com.android.phone",
    "com.android.mms",
    "com.google.android.apps.messaging",
    "com.android.settings",
    "com.android.systemui",
]


def default_screen_time() -> dict:
    # No invented budget and no invented apps: a new phone starts with an empty policy
    # so every number on the dashboard comes from a real report or a parent's choice.
    return {
        "enabled": True,
        "daily_limit_minutes": 0,
        "bedtime": {"enabled": False, "start": "21:30", "end": "07:00"},
        "app_limits": {},
        "always_allowed": [],
        "schedules": [],
    }

# The first builds shipped this sample policy with fixed app limits. An installation that
# never edited it still shows those invented numbers, so start-up replaces that exact
# config with the empty default. A config a parent changed is left alone.
PLACEHOLDER_SCREEN_TIME = {
    "enabled": True,
    "daily_limit_minutes": 195,
    "bedtime": {"enabled": True, "start": "21:30", "end": "07:00"},
    "app_limits": {
        "com.instagram.android": {"enabled": True, "daily_minutes": 30},
        "com.zhiliaoapp.musically": {"enabled": True, "daily_minutes": 20},
        "com.google.android.youtube": {"enabled": False, "daily_minutes": 45},
        "com.whatsapp": {"enabled": False, "daily_minutes": 60},
    },
    "always_allowed": [],
    "schedules": [],
}


def is_placeholder(config: dict | None) -> bool:
    return bool(config) and config == PLACEHOLDER_SCREEN_TIME


def default_config(policy_type: str) -> dict:
    if policy_type == "screen_time":
        return default_screen_time()
    if policy_type == "notifications":
        return {"mode": "metadata_only", "paused": False, "allowlist": []}
    if policy_type == "location":
        return {"sharing": True, "interval_seconds": 300}
    if policy_type == "files":
        return {"sharing": False, "note": "Files are shared only when the Companion user picks them."}
    return {}


def _minutes(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _in_window(now: time, start: str, end: str) -> bool:
    try:
        s = time.fromisoformat(start)
        e = time.fromisoformat(end)
    except ValueError:
        return False
    if s <= e:
        return s <= now < e
    return now >= s or now < e


def evaluate(
    config: dict,
    package: str,
    local_now: datetime,
    app_seconds_today: int,
    device_seconds_today: int,
) -> dict:
    reasons: list[dict] = []

    def allow(extra: str | None = None) -> dict:
        if extra:
            reasons.append({"code": extra, "detail": "Allowed by policy"})
        return _result("ALLOW", reasons)

    if not config.get("enabled", True):
        return allow("policy_disabled")

    always = ESSENTIAL_PACKAGES + [p for p in config.get("always_allowed", []) if isinstance(p, str)]
    if package in always:
        return allow("essential_allowlist")

    if package in (config.get("blocked_apps") or []):
        reasons.append({"code": "app_blocked", "detail": "App is on the blocked list"})
        return _result("RECOMMEND_BLOCK", reasons)

    for schedule in config.get("schedules") or []:
        if not schedule.get("enabled", True):
            continue
        days = schedule.get("weekdays") or []
        today = local_now.weekday()  # Monday = 0
        if days and today not in days:
            continue
        if _in_window(local_now.time(), schedule.get("start", "00:00"), schedule.get("end", "00:00")):
            reasons.append(
                {
                    "code": "schedule_block",
                    "detail": f"Blocked by schedule {schedule.get('label') or schedule.get('start') + '-' + schedule.get('end')}",
                }
            )
            return _result("RECOMMEND_BLOCK", reasons)

    bedtime = config.get("bedtime") or {}
    if bedtime.get("enabled") and _in_window(
        local_now.time(), bedtime.get("start", "21:30"), bedtime.get("end", "07:00")
    ):
        reasons.append({"code": "bedtime", "detail": "Inside bedtime window"})
        return _result("RECOMMEND_BLOCK", reasons)

    limit = (config.get("app_limits") or {}).get(package) or {}
    app_limit_minutes = _minutes(limit.get("daily_minutes")) if limit.get("enabled") else 0
    if app_limit_minutes and app_seconds_today >= app_limit_minutes * 60:
        reasons.append(
            {
                "code": "app_limit",
                "detail": f"{app_seconds_today // 60} min used of {app_limit_minutes} min",
            }
        )
        return _result("RECOMMEND_BLOCK", reasons)

    device_limit = _minutes(config.get("daily_limit_minutes"))
    if device_limit and device_seconds_today >= device_limit * 60:
        reasons.append(
            {
                "code": "daily_limit",
                "detail": f"{device_seconds_today // 60} min used of {device_limit} min today",
            }
        )
        return _result("RECOMMEND_BLOCK", reasons)

    if app_limit_minutes:
        reasons.append(
            {
                "code": "app_limit_ok",
                "detail": f"{app_seconds_today // 60} of {app_limit_minutes} min used",
            }
        )
    return _result("ALLOW", reasons)


def _result(decision: str, reasons: list[dict]) -> dict:
    return {
        "decision": decision,
        "reasons": reasons,
        "enforcement": "policy_recommendation",
        "enforcement_note": (
            "A standard Android app cannot force-stop another app. The Companion shows a "
            "reminder; hard blocking requires a device-owner managed device."
        ),
    }
