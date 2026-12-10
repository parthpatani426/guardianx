"""Usage aggregation (spec 8.5): pair foreground/background events, split at midnight."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from sqlalchemy import func

from ..models import AppCatalog, Device, UsageDaily, UsageOpenSession
from ..timeutil import day_bounds_utc, local_date, parse_dt, tz, utcnow

MAX_INTERVAL_SECONDS = 8 * 3600  # bound a session that never received a background event


def _midnight_utc(day, timezone_name: str) -> datetime:
    local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz(timezone_name))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _add_seconds(db, device: Device, package: str, day, seconds: int) -> None:
    if seconds <= 0:
        return
    key = day.isoformat()
    row = (
        db.query(UsageDaily)
        .filter(
            UsageDaily.device_id == device.id,
            UsageDaily.package_name == package,
            UsageDaily.local_date == key,
        )
        .one_or_none()
    )
    if row is None:
        row = UsageDaily(
            device_id=device.id,
            package_name=package,
            local_date=key,
            timezone=device.timezone,
            usage_seconds=0,
        )
        db.add(row)
    row.usage_seconds = (row.usage_seconds or 0) + seconds


def add_interval(db, device: Device, package: str, start: datetime, end: datetime) -> int:
    """Attribute [start, end) to the device's local calendar days. Returns seconds stored."""
    if end <= start:
        return 0
    if (end - start).total_seconds() > MAX_INTERVAL_SECONDS:
        end = start + timedelta(seconds=MAX_INTERVAL_SECONDS)
    total = 0
    cursor = start
    guard = 0
    while cursor < end and guard < 40:
        guard += 1
        day = local_date(cursor, device.timezone)
        boundary = _midnight_utc(day, device.timezone)
        segment_end = min(end, boundary) if boundary > cursor else end
        seconds = int((segment_end - cursor).total_seconds())
        _add_seconds(db, device, package, day, seconds)
        total += max(seconds, 0)
        cursor = segment_end
    return total


def ingest_events(db, device: Device, events: list[dict]) -> dict:
    """Idempotent-ish pairing of foreground/background events uploaded by the Companion."""
    parsed = []
    for item in events:
        package = (item.get("package") or "").strip()
        kind = (item.get("type") or "").strip().lower()
        if not package or kind not in ("foreground", "background", "pause", "stop"):
            continue
        at = parse_dt(item["at"]) if item.get("at") else utcnow()
        parsed.append((at, package, kind))
    parsed.sort(key=lambda row: row[0])

    closed = 0
    seconds = 0
    for at, package, kind in parsed:
        open_row = (
            db.query(UsageOpenSession)
            .filter(
                UsageOpenSession.device_id == device.id,
                UsageOpenSession.package_name == package,
            )
            .one_or_none()
        )
        if kind == "foreground":
            if open_row is None:
                db.add(
                    UsageOpenSession(
                        device_id=device.id, package_name=package, started_at=at
                    )
                )
                db.flush()
            continue
        if open_row is None:
            continue  # a background event without a matching foreground: ignore
        seconds += add_interval(db, device, package, open_row.started_at, at)
        db.delete(open_row)
        db.flush()
        closed += 1
    db.flush()
    return {"closed_intervals": closed, "seconds_recorded": seconds}


def _catalog(db, device: Device) -> dict[str, AppCatalog]:
    return {
        row.package_name: row
        for row in db.query(AppCatalog).filter(AppCatalog.device_id == device.id).all()
    }


def usage_summary(db, device: Device, day: str | None = None) -> dict:
    catalog = _catalog(db, device)
    today = local_date(utcnow(), device.timezone)
    target = day or today.isoformat()
    rows = (
        db.query(UsageDaily)
        .filter(UsageDaily.device_id == device.id, UsageDaily.local_date == target)
        .order_by(UsageDaily.usage_seconds.desc())
        .all()
    )
    apps = []
    for row in rows:
        meta = catalog.get(row.package_name)
        apps.append(
            {
                "package_name": row.package_name,
                "label": (meta.label if meta else "") or row.package_name.split(".")[-1].title(),
                "category": (meta.category if meta else "Other"),
                "seconds": row.usage_seconds,
            }
        )

    week_start = (today - timedelta(days=6)).isoformat()
    totals_rows = (
        db.query(UsageDaily.local_date, func.sum(UsageDaily.usage_seconds))
        .filter(
            UsageDaily.device_id == device.id,
            UsageDaily.local_date >= week_start,
            UsageDaily.local_date <= today.isoformat(),
        )
        .group_by(UsageDaily.local_date)
        .all()
    )
    totals = {row[0]: int(row[1] or 0) for row in totals_rows}
    trend = []
    for offset in range(6, -1, -1):
        d = (today - timedelta(days=offset)).isoformat()
        trend.append({"date": d, "seconds": totals.get(d, 0)})

    categories: dict[str, int] = {}
    for app in apps:
        categories[app["category"]] = categories.get(app["category"], 0) + app["seconds"]

    return {
        "date": target,
        "total_seconds": sum(app["seconds"] for app in apps),
        "apps": apps,
        "categories": [
            {"name": name, "seconds": seconds}
            for name, seconds in sorted(categories.items(), key=lambda kv: -kv[1])
        ],
        "trend": trend,
        "timezone": device.timezone,
        "generated_at": utcnow().isoformat() + "Z",
        "source": "companion_upload",
    }


def app_seconds_today(db, device: Device, package: str) -> int:
    day = local_date(utcnow(), device.timezone).isoformat()
    value = (
        db.query(func.sum(UsageDaily.usage_seconds))
        .filter(
            UsageDaily.device_id == device.id,
            UsageDaily.package_name == package,
            UsageDaily.local_date == day,
        )
        .scalar()
    )
    return int(value or 0)


def device_seconds_today(db, device: Device) -> int:
    day = local_date(utcnow(), device.timezone).isoformat()
    value = (
        db.query(func.sum(UsageDaily.usage_seconds))
        .filter(UsageDaily.device_id == device.id, UsageDaily.local_date == day)
        .scalar()
    )
    return int(value or 0)


def day_range(day: str, timezone_name: str):
    return day_bounds_utc(day, timezone_name)
