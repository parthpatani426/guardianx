"""Development seed: a family, a paired Companion device and believable history.

Run directly with `python -m app.seed --reset`. The API also seeds an empty
database on first boot when GUARDIANX_SEED_DEMO is enabled.
"""
from __future__ import annotations

import math
import sys
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func

from .db import SessionLocal, engine
from .models import (
    AppCatalog,
    Base,
    Consent,
    Device,
    DeviceLink,
    Family,
    FamilyMember,
    Geofence,
    Location,
    Notification,
    Policy,
    PolicyAck,
    UsageDaily,
    User,
)
from .security import hash_password
from .services.geo import evaluate_geofences
from .services.policy import default_config
from .services.provisioning import ensure_defaults
from .services.usage import add_interval
from .timeutil import local_date, tz, utcnow

DEMO_EMAIL = "parent@guardianx.local"
DEMO_PASSWORD = "guardianx123"
FAMILY_NAME = "Sharma Family"
DEVICE_TZ = "Europe/Warsaw"
HOME = (52.1712, 21.0124)
SCHOOL = (52.1868, 21.0333)

APPS = [
    ("com.instagram.android", "Instagram", "Social"),
    ("com.whatsapp", "WhatsApp", "Communication"),
    ("com.google.android.youtube", "YouTube", "Entertainment"),
    ("com.zhiliaoapp.musically", "TikTok", "Entertainment"),
    ("com.android.chrome", "Chrome", "Utility"),
    ("com.mojang.minecraftpe", "Minecraft", "Games"),
    ("com.spotify.music", "Spotify", "Entertainment"),
]

# The sessions the demo device "used" today. Relative to the moment of seeding/refresh.
TODAY_SESSIONS = [
    ("com.google.android.youtube", 4.2, 22),
    ("com.whatsapp", 3.1, 26),
    ("com.instagram.android", 2.0, 28),
    ("com.mojang.minecraftpe", 1.4, 21),
    ("com.zhiliaoapp.musically", 0.9, 18),
    ("com.spotify.music", 0.4, 12),
]


def _local_to_utc(day: date, hour: int, minute: int, tzname: str = DEVICE_TZ) -> datetime:
    local = datetime.combine(day, time(hour, minute), tzinfo=tz(tzname))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _interp(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _add_today_usage(db, device: Device, now: datetime) -> None:
    for package, hours_ago, minutes in TODAY_SESSIONS:
        end = now - timedelta(hours=hours_ago)
        add_interval(db, device, package, end - timedelta(minutes=minutes), end)


def _add_trip(db, device: Device, fences: list[Geofence], start: datetime) -> None:
    """Home -> school drive, pushed through the real geofence state machine."""
    points: list[tuple[datetime, float, float]] = []
    for index in range(16):
        t = index / 15
        lat, lon = _interp(HOME, SCHOOL, t)
        jitter = math.sin(index * 1.7) * 0.00035
        points.append((start + timedelta(seconds=120 * index), lat + jitter, lon + jitter))
    for index in range(4):
        points.append((start + timedelta(seconds=120 * (16 + index)), SCHOOL[0], SCHOOL[1]))

    for captured, lat, lon in points:
        row = Location(
            device_id=device.id,
            latitude=lat,
            longitude=lon,
            accuracy_m=8.0 + abs(math.sin(lat * 10)) * 12,
            captured_at=captured,
            received_at=captured + timedelta(seconds=3),
            quality="good",
        )
        db.add(row)
        db.flush()
        evaluate_geofences(db, device, row, fences)


def seed_demo(db) -> None:
    now = utcnow()
    user = User(
        email=DEMO_EMAIL,
        display_name="Parth Sharma",
        password_hash=hash_password(DEMO_PASSWORD),
        created_at=now - timedelta(days=12),
    )
    db.add(user)
    db.flush()

    family = Family(name=FAMILY_NAME, owner_user_id=user.id, created_at=now - timedelta(days=12))
    db.add(family)
    db.flush()
    db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))

    device = Device(
        family_id=family.id,
        label="Emily's phone",
        platform="android",
        model="Pixel 7",
        os_version="Android 14",
        app_version="1.0.0",
        timezone=DEVICE_TZ,
        status="active",
        created_at=now - timedelta(days=11),
        last_seen_at=now - timedelta(minutes=3),
        battery_pct=82,
        charging=False,
        storage_free_mb=18_432,
        storage_total_mb=64_000,
        connectivity="wifi",
        health_at=now - timedelta(minutes=3),
    )
    db.add(device)
    db.flush()
    db.add(
        DeviceLink(
            family_id=family.id,
            device_id=device.id,
            relationship_label="Daughter",
            status="active",
            linked_at=now - timedelta(days=11),
        )
    )

    ensure_defaults(db, device)
    for category in ("location", "usage", "notifications"):
        row = (
            db.query(Consent)
            .filter(Consent.device_id == device.id, Consent.data_category == category)
            .one()
        )
        row.granted = True
        row.granted_at = now - timedelta(days=11)
        row.updated_at = now - timedelta(days=1)

    screen_time = (
        db.query(Policy)
        .filter(Policy.device_id == device.id, Policy.policy_type == "screen_time")
        .one()
    )
    config = default_config("screen_time")
    config["daily_limit_minutes"] = 195
    config["app_limits"] = {
        "com.instagram.android": {"enabled": True, "daily_minutes": 30},
        "com.zhiliaoapp.musically": {"enabled": True, "daily_minutes": 20},
        "com.google.android.youtube": {"enabled": False, "daily_minutes": 45},
        "com.whatsapp": {"enabled": False, "daily_minutes": 60},
    }
    screen_time.config_json = config
    screen_time.version = 3
    screen_time.updated_at = now - timedelta(days=1, hours=2)
    db.add(
        PolicyAck(
            policy_id=screen_time.id,
            device_id=device.id,
            applied_version=3,
            status="applied",
            ack_at=now - timedelta(days=1, hours=1),
        )
    )

    home_fence = Geofence(
        family_id=family.id,
        name="Home",
        center_lat=HOME[0],
        center_lon=HOME[1],
        radius_m=250,
        created_at=now - timedelta(days=10),
    )
    school_fence = Geofence(
        family_id=family.id,
        name="School",
        center_lat=SCHOOL[0],
        center_lon=SCHOOL[1],
        radius_m=200,
        created_at=now - timedelta(days=10),
    )
    db.add_all([home_fence, school_fence])
    db.flush()

    for package, label, category in APPS:
        db.add(
            AppCatalog(
                device_id=device.id,
                package_name=package,
                label=label,
                category=category,
                version_name="1.0",
                observed_at=now - timedelta(days=1),
            )
        )

    # A real trip: home -> school, evaluated through the geofence state machine.
    _add_trip(db, device, [home_fence, school_fence], now - timedelta(minutes=70))

    # Usage built through the real aggregator, so midnight splitting is exercised.
    today = local_date(now, DEVICE_TZ)
    _add_today_usage(db, device, now)

    for offset in (1, 2, 3):
        day = today - timedelta(days=offset)
        for package, minutes in (
            ("com.instagram.android", 48 + offset * 6),
            ("com.google.android.youtube", 62 - offset * 4),
            ("com.whatsapp", 54 + offset * 3),
            ("com.zhiliaoapp.musically", 39 + offset * 2),
            ("com.mojang.minecraftpe", 24),
        ):
            start_local = _local_to_utc(day, 16, 0)
            add_interval(db, device, package, start_local, start_local + timedelta(minutes=minutes))

    for package, category, minutes_ago in (
        ("com.instagram.android", "social", 5),
        ("com.whatsapp", "msg", 21),
        ("com.google.android.youtube", "recommendation", 64),
    ):
        db.add(
            Notification(
                device_id=device.id,
                package_name=package,
                category=category,
                title_redacted="",
                posted_at=now - timedelta(minutes=minutes_ago),
            )
        )

    db.commit()


def seed_if_empty() -> bool:
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        if db.query(User).count() > 0:
            return False
        seed_demo(db)
        return True
    finally:
        db.close()


def refresh_demo(db) -> bool:
    """Bring the demo family back to "today" after the machine has been idle.

    The seed is written relative to the moment it ran, so a database created two weeks
    ago shows an empty screen for today, a stale map pin and an old heartbeat. This tops
    the demo device up: usage for today, a fresh trip and a recent "seen". It never
    duplicates a day, never rewrites history, and never touches a non-demo account.
    """
    user = db.query(User).filter(User.email == DEMO_EMAIL).one_or_none()
    if user is None:
        return False
    family = (
        db.query(Family)
        .filter(Family.owner_user_id == user.id)
        .order_by(Family.created_at.asc())
        .first()
    )
    if family is None:
        return False
    device = (
        db.query(Device)
        .filter(Device.family_id == family.id, Device.revoked_at.is_(None))
        .order_by(Device.created_at.asc())
        .first()
    )
    if device is None:
        return False

    now = utcnow()
    today = local_date(now, device.timezone).isoformat()
    changed = False
    if not db.query(UsageDaily).filter(
        UsageDaily.device_id == device.id, UsageDaily.local_date == today
    ).count():
        _add_today_usage(db, device, now)
        changed = True

    newest = (
        db.query(func.max(Location.captured_at))
        .filter(Location.device_id == device.id)
        .scalar()
    )
    if newest is None or newest < now - timedelta(minutes=90):
        fences = db.query(Geofence).filter(Geofence.family_id == family.id).all()
        _add_trip(db, device, fences, now - timedelta(minutes=25))
        changed = True

    if changed:
        device.last_seen_at = now
        device.health_at = now
        db.commit()
    return changed


def ensure_demo_fresh() -> bool:
    """Open a session and keep the demo data current. Safe to call on every boot."""
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        return refresh_demo(db)
    finally:
        db.close()


def reset_and_seed() -> None:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        seed_demo(db)
    finally:
        db.close()


if __name__ == "__main__":
    if "--reset" in sys.argv:
        reset_and_seed()
    else:
        created = seed_if_empty()
        if not created:
            print("Database already has users; nothing seeded (use --reset to rebuild).")
    print(f"Demo parent login: {DEMO_EMAIL} / {DEMO_PASSWORD}")
