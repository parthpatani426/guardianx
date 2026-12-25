"""Pydantic request/response contracts."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=120)
    family_name: str = Field(default="My family", max_length=120)


class RegisterCodeRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class RegisterConfirmRequest(BaseModel):
    """Finish a password sign-up after the emailed verification code was checked."""

    email: str = Field(min_length=3, max_length=255)
    code: str = Field(min_length=4, max_length=10)
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=120)
    family_name: str = Field(default="My family", max_length=120)


class LoginRequest(BaseModel):
    email: str
    password: str


class AccountUpdate(BaseModel):
    """Profile changes need the current password, so a stolen token changes nothing."""

    current_password: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=255)


class GoogleExchange(BaseModel):
    code: str = Field(min_length=8, max_length=200)


class OtpRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    purpose: Literal["login", "register"] = "login"


class OtpVerify(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    code: str = Field(min_length=4, max_length=10)


class FamilyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class EnrollmentRequest(BaseModel):
    code: str = Field(min_length=4, max_length=40)
    platform: str = "android"
    model: str = Field(default="", max_length=120)
    os_version: str = Field(default="", max_length=40)
    app_version: str = Field(default="0.1.0", max_length=40)
    timezone: str = Field(default="UTC", max_length=64)
    label: str = Field(default="Child device", max_length=120)
    relationship_label: str = Field(default="Child device", max_length=80)


class EnrollmentDecision(BaseModel):
    decision: Literal["approve", "reject"] = "approve"


class ConsentUpdate(BaseModel):
    category: Literal[
        "location", "usage", "notifications", "files", "screen", "camera", "microphone", "device_health"
    ]
    granted: bool


class LocationPoint(BaseModel):
    latitude: float
    longitude: float
    accuracy_m: float | None = None
    captured_at: str | None = None
    event_id: str | None = Field(default=None, max_length=64)


class LocationUpload(BaseModel):
    points: list[LocationPoint] = Field(default_factory=list, max_length=200)


class UsageEvent(BaseModel):
    package: str = Field(max_length=200)
    type: Literal["foreground", "background", "pause", "stop"]
    at: str | None = None


class UsageUpload(BaseModel):
    events: list[UsageEvent] = Field(default_factory=list, max_length=500)


class AppInfo(BaseModel):
    package_name: str = Field(max_length=200)
    label: str = Field(default="", max_length=120)
    category: str = Field(default="Other", max_length=60)
    version_name: str = Field(default="", max_length=40)


class AppUpload(BaseModel):
    apps: list[AppInfo] = Field(default_factory=list, max_length=400)


class NotificationItem(BaseModel):
    package: str = Field(max_length=200)
    category: str = Field(default="other", max_length=60)
    title: str | None = Field(default=None, max_length=200)
    posted_at: str | None = None
    event_id: str | None = Field(default=None, max_length=64)


class NotificationUpload(BaseModel):
    items: list[NotificationItem] = Field(default_factory=list, max_length=200)


class Heartbeat(BaseModel):
    battery_pct: int | None = Field(default=None, ge=0, le=100)
    charging: bool | None = None
    storage_free_mb: int | None = Field(default=None, ge=0)
    storage_total_mb: int | None = Field(default=None, ge=0)
    connectivity: str | None = Field(default=None, max_length=40)
    timezone: str | None = Field(default=None, max_length=64)
    app_version: str | None = Field(default=None, max_length=40)


class PolicyUpdate(BaseModel):
    config: dict[str, Any]
    version: int | None = None


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class PasswordResetConfirm(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    code: str = Field(min_length=4, max_length=10)
    password: str = Field(min_length=8, max_length=200)


class PolicyAck(BaseModel):
    applied_version: int
    status: str = "applied"
    note: str = ""


class GeofenceCreate(BaseModel):
    family_id: str
    name: str = Field(min_length=1, max_length=120)
    center_lat: float = Field(ge=-90, le=90)
    center_lon: float = Field(ge=-180, le=180)
    radius_m: float = Field(default=200, ge=25, le=5000)
    enabled: bool = True


class GeofenceUpdate(BaseModel):
    name: str | None = None
    center_lat: float | None = Field(default=None, ge=-90, le=90)
    center_lon: float | None = Field(default=None, ge=-180, le=180)
    radius_m: float | None = Field(default=None, ge=25, le=5000)
    enabled: bool | None = None


class MediaSessionCreate(BaseModel):
    device_id: str
    type: Literal[
        "screen",
        "screen_mic",
        "camera_front",
        "camera_rear",
        "camera_front_mic",
        "camera_rear_mic",
        "microphone",
    ]
    purpose: str = Field(default="", max_length=240)
    duration_minutes: int = Field(default=5, ge=1, le=30)


class MediaDecision(BaseModel):
    decision: Literal["approve", "deny"]
    reason: str = Field(default="", max_length=240)
    # "approve and stop asking": 0 keeps the per-request behaviour
    remember_hours: int = Field(default=0, ge=0, le=168)


class MediaGrantCreate(BaseModel):
    """Standing approval from the phone. hours=0 means "until I switch it off"."""

    capability: Literal["screen", "camera", "microphone"]
    hours: int = Field(default=0, ge=0, le=168)
    max_session_seconds: int = Field(default=300, ge=30, le=1800)


class CommandCreate(BaseModel):
    type: Literal["pause_sharing", "resume_sharing", "lock_reminder", "add_time"]
    minutes: int = Field(default=15, ge=1, le=120)


class CommandAck(BaseModel):
    status: Literal["applied", "unsupported", "declined"]
    note: str = Field(default="", max_length=240)


class PolicyEvaluate(BaseModel):
    package: str
    at: str | None = None


class CheckInRequest(BaseModel):
    """A parent asks the child's phone for a short answer."""

    prompt: str = Field(default="Where are you?", max_length=240)
    minutes: int = Field(default=30, ge=1, le=240)


class CheckInAnswer(BaseModel):
    """The phone's reply. Coordinates are optional and only stored on the check-in."""

    message: str = Field(default="", max_length=500)
    request_id: str | None = Field(default=None, max_length=36)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)

