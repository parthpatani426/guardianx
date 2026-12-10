"""Time helpers. Everything is persisted as naive UTC; the API always emits `...Z`."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_dt(value) -> datetime:
    """Accept ISO-8601 strings / datetimes and normalise to naive UTC."""
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError("invalid timestamp")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return ZoneInfo("UTC")


def to_local(dt: datetime, tzname: str | None) -> datetime:
    """Naive UTC -> naive local wall clock time for the device timezone."""
    aware = dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(tz(tzname)).replace(tzinfo=None)


def local_date(dt: datetime, tzname: str | None) -> "datetime.date":
    return to_local(dt, tzname).date()


def day_bounds_utc(day: str, tzname: str | None) -> tuple[datetime, datetime]:
    """Inclusive/exclusive UTC bounds for a local calendar date (YYYY-MM-DD)."""
    local_day = datetime.fromisoformat(day).date()
    start_local = datetime.combine(local_day, datetime.min.time(), tzinfo=tz(tzname))
    end_local = datetime.combine(local_day + timedelta(days=1), datetime.min.time(), tzinfo=tz(tzname))
    return (
        start_local.astimezone(timezone.utc).replace(tzinfo=None),
        end_local.astimezone(timezone.utc).replace(tzinfo=None),
    )
