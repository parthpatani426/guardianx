"""Retention worker (spec 11): purge expired telemetry on a schedule.

Run nightly: `python -m app.retention` (see deploy/ for a cron example).
"""
from __future__ import annotations

from datetime import timedelta

from .config import settings
from .db import SessionLocal
from .models import AuditEvent, EnrollmentToken, Location, MediaSession, Notification
from .timeutil import utcnow


def purge(db) -> dict:
    now = utcnow()
    removed = {}
    removed["locations"] = (
        db.query(Location)
        .filter(Location.captured_at < now - timedelta(days=settings.location_retention_days))
        .delete(synchronize_session=False)
    )
    removed["notifications"] = (
        db.query(Notification)
        .filter(
            Notification.posted_at
            < now - timedelta(days=settings.notification_retention_days)
        )
        .delete(synchronize_session=False)
    )
    removed["audit_events"] = (
        db.query(AuditEvent)
        .filter(AuditEvent.created_at < now - timedelta(days=settings.audit_retention_days))
        .delete(synchronize_session=False)
    )
    removed["enrollment_tokens"] = (
        db.query(EnrollmentToken)
        .filter(EnrollmentToken.expires_at < now - timedelta(days=1))
        .delete(synchronize_session=False)
    )
    removed["media_sessions"] = (
        db.query(MediaSession)
        .filter(
            MediaSession.status.in_(["DENIED", "EXPIRED", "STOPPED", "REVOKED"]),
            MediaSession.requested_at < now - timedelta(days=30),
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return removed


if __name__ == "__main__":
    db = SessionLocal()
    try:
        result = purge(db)
        print("GuardianX retention purge:", ", ".join(f"{k}={v}" for k, v in result.items()))
    finally:
        db.close()
