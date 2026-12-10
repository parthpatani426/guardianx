"""Location validation, route segmentation and the geofence state machine (spec 8.2-8.4)."""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from ..config import settings
from ..models import Device, Geofence, GeofenceEvent, GeofenceState, Location
from ..timeutil import iso, utcnow

EARTH_RADIUS_M = 6_371_008.8
INSIDE, OUTSIDE, UNKNOWN = "INSIDE", "OUTSIDE", "UNKNOWN"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def classify_point(
    lat: float, lon: float, accuracy: float | None, captured_at: datetime, received_at: datetime
) -> str:
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return "invalid"
    age = (received_at - captured_at).total_seconds()
    if age > settings.stale_point_seconds or age < -settings.stale_point_seconds:
        return "stale"
    if accuracy is not None and accuracy > settings.max_accuracy_m:
        return "low_accuracy"
    return "good"


def geofence_state(
    lat: float, lon: float, fence: Geofence, hysteresis_m: float | None = None
) -> tuple[str | None, float]:
    """Return (raw_state_or_None_when_inside_the_hysteresis_band, distance)."""
    h = settings.geofence_hysteresis_m if hysteresis_m is None else hysteresis_m
    distance = haversine_m(lat, lon, fence.center_lat, fence.center_lon)
    if distance <= max(0.0, fence.radius_m - h):
        return INSIDE, distance
    if distance >= fence.radius_m + h:
        return OUTSIDE, distance
    return None, distance


def evaluate_geofences(
    db, device: Device, point: Location, fences: list[Geofence]
) -> list[dict]:
    """Advance the per-fence state machine; emit only confirmed transitions."""
    emitted: list[dict] = []
    if point.quality in ("stale", "invalid"):
        return emitted  # fail closed: keep the previous confirmed state

    for fence in fences:
        if not fence.enabled:
            continue
        raw, distance = geofence_state(point.latitude, point.longitude, fence)
        row = (
            db.query(GeofenceState)
            .filter(GeofenceState.geofence_id == fence.id, GeofenceState.device_id == device.id)
            .one_or_none()
        )
        if row is None:
            row = GeofenceState(
                geofence_id=fence.id,
                device_id=device.id,
                state=UNKNOWN,
                candidate_state=None,
                candidate_since=None,
            )
            db.add(row)
            db.flush()

        if raw is None:
            continue  # inside the hysteresis band: retain the state, keep pending dwell

        if row.state == raw:
            row.candidate_state = None
            row.candidate_since = None
            continue

        if row.candidate_state != raw or row.candidate_since is None:
            row.candidate_state = raw
            row.candidate_since = point.captured_at
            continue

        dwell = (point.captured_at - row.candidate_since).total_seconds()
        if dwell < settings.geofence_dwell_seconds:
            continue

        previous = row.state
        row.state = raw
        row.confirmed_at = point.captured_at
        row.candidate_state = None
        row.candidate_since = None

        if previous == UNKNOWN:
            # First confirmed observation: record the state, never alert on it.
            continue

        dedupe = f"{fence.id}:{raw}:{row.confirmed_at.isoformat()}"
        exists = db.query(GeofenceEvent).filter(GeofenceEvent.dedupe_key == dedupe).one_or_none()
        if exists:
            continue
        event = GeofenceEvent(
            geofence_id=fence.id,
            device_id=device.id,
            event_type=raw,
            occurred_at=point.captured_at,
            dedupe_key=dedupe,
            distance_m=round(distance, 1),
        )
        db.add(event)
        db.flush()
        emitted.append(
            {
                "id": event.id,
                "type": raw,
                "geofence": fence.name,
                "geofence_id": fence.id,
                "device_id": device.id,
                "occurred_at": iso(event.occurred_at),
                "previous_state": previous,
                "distance_m": round(distance, 1),
            }
        )
    return emitted


def build_route(points: list[Location], gap_seconds: int = 900, jump_m: float = 3000) -> dict:
    """Split history into segments, drop duplicates/invalid coordinates (spec 8.4)."""
    ordered = sorted(points, key=lambda p: p.captured_at)
    seen: set[str] = set()
    cleaned: list[Location] = []
    for p in ordered:
        key = p.event_id or f"{p.captured_at.isoformat()}:{p.latitude}:{p.longitude}"
        if key in seen:
            continue
        if not (-90 <= p.latitude <= 90) or not (-180 <= p.longitude <= 180):
            continue
        seen.add(key)
        cleaned.append(p)

    segments: list[dict] = []
    current: list[Location] = []
    distance_total = 0.0
    previous: Location | None = None
    for p in cleaned:
        if previous is not None:
            gap = (p.captured_at - previous.captured_at).total_seconds()
            step = haversine_m(previous.latitude, previous.longitude, p.latitude, p.longitude)
            if gap > gap_seconds or step > jump_m:
                if current:
                    segments.append(_segment(current))
                current = []
            else:
                distance_total += step
        current.append(p)
        previous = p
    if current:
        segments.append(_segment(current))

    return {
        "points": [_point(p) for p in cleaned],
        "segments": segments,
        "distance_m": round(distance_total, 1),
        "gaps": len(segments) - 1 if len(segments) > 1 else 0,
        "first_at": iso(cleaned[0].captured_at) if cleaned else None,
        "last_at": iso(cleaned[-1].captured_at) if cleaned else None,
    }


def _point(p: Location) -> dict:
    return {
        "lat": p.latitude,
        "lon": p.longitude,
        "accuracy_m": p.accuracy_m,
        "captured_at": iso(p.captured_at),
        "quality": p.quality,
    }


def _segment(points: list[Location]) -> dict:
    distance = 0.0
    for a, b in zip(points, points[1:]):
        distance += haversine_m(a.latitude, a.longitude, b.latitude, b.longitude)
    return {
        "points": [_point(p) for p in points],
        "distance_m": round(distance, 1),
        "start_at": iso(points[0].captured_at),
        "end_at": iso(points[-1].captured_at),
    }


def stale_cutoff() -> datetime:
    return utcnow() - timedelta(minutes=15)
