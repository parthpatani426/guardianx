"""GuardianX API + parent console host."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import api_auth, api_devices, api_live, api_media, api_parent, api_telemetry
from .config import BASE_DIR, settings
from .db import SessionLocal, engine
from .events import device_hub, hub
from .media import signal_hub
from .models import Base, FamilyMember, User
from .security import decode_token
from .deps import resolve_device
from .timeutil import iso, utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("guardianx")

WEB_DIR = Path(os.getenv("GUARDIANX_WEB_DIR", str(Path(BASE_DIR).parent / "web")))

CSP = (
    "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self' ws: wss:; base-uri 'none'; frame-ancestors 'none'"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    from .migrate import apply as apply_migrations

    apply_migrations(engine)
    from .db import SessionLocal
    from .services.provisioning import retire_placeholder_policies

    with SessionLocal() as session:
        retired = retire_placeholder_policies(session)
    if retired:
        log.info("Replaced %s sample screen-time policy row(s) with an empty policy", retired)
    loop = asyncio.get_running_loop()
    hub.bind(loop)
    device_hub.bind(loop)
    signal_hub.bind(loop)
    if settings.secret_is_default and not settings.dev_mode:
        raise RuntimeError(
            "GUARDIANX_SECRET is still the development default. Generate one with "
            "python -c 'import secrets;print(secrets.token_urlsafe(48))', put it in .env "
            "and start again. For a throwaway local instance set GUARDIANX_DEV=1."
        )
    log.info(
        "GuardianX %s ready - registration %s, email sign-in %s, Google sign-in %s, media %s",
        app.version,
        "open" if settings.allow_registration else "closed",
        "on" if settings.email_enabled else "off",
        "on" if settings.google_enabled else "off",
        "on" if settings.media_enabled else "off",
    )
    yield


app = FastAPI(
    title="GuardianX",
    version="1.0.0",
    description="Permission-based family safety backend (independent open-source implementation).",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault(
        "Permissions-Policy", "camera=(self), microphone=(self), display-capture=(self)"
    )
    if request.url.path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


for router in (
    api_auth.router,
    api_devices.router,
    api_telemetry.router,
    api_parent.router,
    api_live.router,
    api_media.router,
):
    app.include_router(router)


@app.get("/health")
def health():
    """Liveness plus a real database round-trip, so a monitor sees a broken database."""
    from sqlalchemy import text

    database = {"engine": engine.dialect.name, "ok": False}
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database["ok"] = True
    except Exception as error:  # noqa: BLE001 - report, do not crash the health route
        database["error"] = str(error)[:200]
    return {
        "status": "ok" if database["ok"] else "degraded",
        "service": "guardianx",
        "version": app.version,
        "database": database,
    }


@app.get("/v1/meta")
def meta():
    return {
        "app_name": settings.app_name,
        "version": app.version,
        "tile_url": os.getenv("GUARDIANX_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
        "tile_attribution": "© OpenStreetMap contributors",
        "retention": {
            "location_days": settings.location_retention_days,
            "notification_days": settings.notification_retention_days,
            "audit_days": settings.audit_retention_days,
        },
        "geofence": {
            "hysteresis_m": settings.geofence_hysteresis_m,
            "dwell_seconds": settings.geofence_dwell_seconds,
        },
        "media": {
            "enabled": settings.media_enabled,
            "transport": "webrtc-p2p",
            "stun": bool(settings.stun_urls),
            "turn": bool(settings.turn_url),
            "turn_credentials": (
                "per_session"
                if settings.turn_url and settings.turn_secret
                else "static"
                if settings.turn_url
                else "none"
            ),
            "recording": False,
            "requires_device_approval": True,
            "session_types": [
                "screen",
                "screen_mic",
                "camera_front",
                "camera_rear",
                "camera_front_mic",
                "camera_rear_mic",
                "microphone",
            ],
            "standing_access": {
                "supported": True,
                "capabilities": ["screen", "camera", "microphone"],
                "max_hours": 168,
                "requires_android_system_consent": ["screen"],
            },
        },
        "database": {
            "engine": engine.dialect.name,
            "managed": engine.dialect.name != "sqlite",
        },
        "realtime": {
            "family_socket": "/v1/ws",
            "device_socket": "/v1/device/ws",
            "event_replay": "/v1/families/{family_id}/events",
            "presence_window_seconds": settings.presence_seconds,
        },
        "registration_open": settings.allow_registration,
        "google_login": {"enabled": settings.google_enabled},
        "email_otp": {"enabled": settings.email_enabled},
        "password_reset": {"enabled": settings.email_enabled},
    }


@app.websocket("/v1/ws")
async def family_socket(
    websocket: WebSocket,
    token: str = Query(default=""),
    family_id: str = Query(default=""),
):
    payload = decode_token(token)
    if not payload or payload.get("k") != "user":
        await websocket.close(code=4401)
        return
    db = SessionLocal()
    try:
        user = db.get(User, payload["sub"])
        member = (
            db.query(FamilyMember)
            .filter(FamilyMember.family_id == family_id, FamilyMember.user_id == user.id)
            .one_or_none()
            if user
            else None
        )
    finally:
        db.close()
    if member is None:
        await websocket.close(code=4403)
        return

    await hub.connect(family_id, websocket)
    await websocket.send_json({"type": "ready", "family_id": family_id})
    try:
        while True:
            await websocket.receive_text()  # client keepalive / no inbound commands
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        hub.disconnect(family_id, websocket)


@app.websocket("/v1/device/ws")
async def device_socket(websocket: WebSocket, token: str = Query(default="")):
    """The phone's own socket: commands and requests arrive here without polling."""
    db = SessionLocal()
    try:
        device = resolve_device(db, token)
        device_id = device.id
        family_id = device.family_id
    except Exception:  # noqa: BLE001 - any auth failure closes the socket
        await websocket.close(code=4401)
        return
    finally:
        db.close()

    await device_hub.connect(device_id, websocket)
    hub.publish(
        family_id,
        {"type": "presence", "device_id": device_id, "online": True, "at": iso(utcnow())},
    )
    await websocket.send_json({"type": "ready", "device_id": device_id})
    try:
        while True:
            await websocket.receive_text()  # client keepalive, no inbound commands
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        device_hub.disconnect(device_id, websocket)
        hub.publish(
            family_id,
            {
                "type": "presence",
                "device_id": device_id,
                "online": False,
                "at": iso(utcnow()),
            },
        )


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def _page() -> FileResponse:
    target = WEB_DIR / "index.html"
    if not target.exists():
        return {"service": "guardianx", "docs": "/api/docs"}
    return FileResponse(target, headers={"Cache-Control": "no-cache"})


# Every screen is a real URL, so it can be linked, reloaded and shared. The SPA reads
# the path and renders the matching view; the server owns the routing.
PAGE_PATHS = (
    "/",
    "/login",
    "/register",
    "/dashboard",
    "/usage",
    "/alerts",
    "/profile",
    "/parent",
    "/child",
    "/companion",
)
for _path in PAGE_PATHS:
    app.add_api_route(_path, _page, methods=["GET"], include_in_schema=False)
