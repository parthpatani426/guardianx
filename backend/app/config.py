"""GuardianX runtime configuration (environment driven)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


class Settings:
    """All tunables are documented in `.env.example` and README section 7."""

    def __init__(self) -> None:
        self.app_name = "GuardianX"
        self.secret = os.getenv("GUARDIANX_SECRET", "dev-insecure-change-me")
        self.token_ttl_minutes = _int("GUARDIANX_TOKEN_TTL_MINUTES", 720)
        self.enrollment_ttl_minutes = _int("GUARDIANX_ENROLL_TTL_MINUTES", 15)
        self.location_retention_days = _int("GUARDIANX_LOCATION_RETENTION_DAYS", 14)
        self.notification_retention_days = _int("GUARDIANX_NOTIFICATION_RETENTION_DAYS", 7)
        self.audit_retention_days = _int("GUARDIANX_AUDIT_RETENTION_DAYS", 180)
        self.geofence_hysteresis_m = _int("GUARDIANX_GEOFENCE_HYSTERESIS_M", 50)
        self.geofence_dwell_seconds = _int("GUARDIANX_GEOFENCE_DWELL_SECONDS", 90)

        # Google Sign-In (optional). Leave blank to hide the button entirely.
        self.google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
        self.google_client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
        # Exact URI registered in Google Cloud Console. When empty it is derived from
        # the request (or GUARDIANX_PUBLIC_ORIGIN behind a reverse proxy).
        self.google_redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
        self.google_auth_url = os.getenv(
            "GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth"
        )
        self.google_token_url = os.getenv(
            "GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token"
        )
        self.google_userinfo_url = os.getenv(
            "GOOGLE_USERINFO_URL", "https://openidconnect.googleapis.com/v1/userinfo"
        )
        self.public_origin = os.getenv("GUARDIANX_PUBLIC_ORIGIN", "").strip().rstrip("/")

        # Email delivery for one-time sign-in codes. SMTP wins when both are set.
        self.smtp_host = os.getenv("GUARDIANX_SMTP_HOST", "").strip()
        self.smtp_port = _int("GUARDIANX_SMTP_PORT", 587)
        self.smtp_user = os.getenv("GUARDIANX_SMTP_USER", "").strip()
        self.smtp_password = os.getenv("GUARDIANX_SMTP_PASSWORD", "")
        self.smtp_tls = os.getenv("GUARDIANX_SMTP_TLS", "1") == "1"
        self.mail_from = os.getenv("GUARDIANX_MAIL_FROM", "").strip()
        self.resend_api_key = os.getenv("RESEND_API_KEY", "").strip()
        self.resend_api_url = os.getenv("RESEND_API_URL", "https://api.resend.com/emails")
        # Local development only: print codes to the log instead of sending them.
        self.otp_dev_log = os.getenv("GUARDIANX_OTP_DEV_LOG", "0") == "1"

        # How long a heartbeat keeps a phone "online" on the live board.
        self.presence_seconds = _int("GUARDIANX_PRESENCE_SECONDS", 120)

        self.max_accuracy_m = _int("GUARDIANX_MAX_ACCURACY_M", 200)
        self.stale_point_seconds = _int("GUARDIANX_STALE_POINT_SECONDS", 600)
        self.allow_registration = os.getenv("GUARDIANX_ALLOW_REGISTRATION", "1") == "1"
        # Local-only switch: allows the development signing secret. Never set it on a
        # server that real families use.
        self.dev_mode = os.getenv("GUARDIANX_DEV", "0") == "1"
        self.cors_origins = [
            o.strip() for o in os.getenv("GUARDIANX_CORS_ORIGINS", "").split(",") if o.strip()
        ]
        # WebRTC signalling: media stays peer-to-peer, the server only relays SDP/ICE.
        self.media_enabled = os.getenv("GUARDIANX_MEDIA_ENABLED", "1") == "1"
        self.stun_urls = [
            u.strip()
            for u in os.getenv(
                "GUARDIANX_STUN_URLS", "stun:stun.l.google.com:19302"
            ).split(",")
            if u.strip()
        ]
        self.turn_url = os.getenv("GUARDIANX_TURN_URL", "").strip()
        self.turn_username = os.getenv("GUARDIANX_TURN_USERNAME", "").strip()
        self.turn_credential = os.getenv("GUARDIANX_TURN_CREDENTIAL", "").strip()
        # coturn `use-auth-secret`: short-lived credentials derived per session.
        self.turn_secret = os.getenv("GUARDIANX_TURN_SECRET", "").strip()
        self.media_ttl_seconds = _int("GUARDIANX_MEDIA_CREDENTIAL_TTL", 3600)

    @property
    def secret_is_default(self) -> bool:
        """True while the placeholder secret from `.env.example` is still in use."""
        return self.secret.strip() in ("", "dev-insecure-change-me")

    @property
    def google_enabled(self) -> bool:
        """True only when both halves of the OAuth client are present."""
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def email_enabled(self) -> bool:
        """True when a sign-in code can actually be delivered."""
        return bool(self.smtp_host or self.resend_api_key or self.otp_dev_log)


settings = Settings()
