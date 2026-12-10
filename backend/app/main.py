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

from . import api_auth, api_devices, api_media, api_parent, api_telemetry
from .config import BASE_DIR, settings
from .db import SessionLocal, engine
from .events import hub
from .media import signal_hub
from .models import Base, FamilyMember, User
from .security import decode_token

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
    loop = asyncio.get_running_loop()
    hub.bind(loop)
    signal_hub.bind(loop)
    if settings.dev_seed:
        from .seed import ensure_demo_fresh, seed_if_empty

        try:
            if seed_if_empty():
                log.info("Seeded the demo family %s", "parent@guardianx.local")
            elif ensure_demo_fresh():
                log.info("Demo family refreshed to today (usage, trip, heartbeat)")
        except Exception as exc:  # noqa: BLE001 - a demo refresh must never block boot
            log.warning("Demo seed refresh skipped: %s", exc)
    if settings.secret.startswith("dev-insecure"):
        log.warning("GUARDIANX_SECRET is the development default - set a real secret before exposing this server.")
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
    api_media.router,
):
    app.include_router(router)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "guardianx",
        "version": app.version,
        "seed_demo": settings.dev_seed,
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
            "standing_access": {
                "supported": True,
                "capabilities": ["screen", "camera", "microphone"],
                "max_hours": 168,
                "requires_android_system_consent": ["screen"],
            },
        },
        "registration_open": settings.allow_registration,
        "google_login": {"enabled": settings.google_enabled},
        "email_otp": {"enabled": settings.email_enabled},
        "demo_login": {"email": "parent@guardianx.local", "password": "guardianx123"}
        if settings.dev_seed
        else None,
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
    "/companion",
)
for _path in PAGE_PATHS:
    app.add_api_route(_path, _page, methods=["GET"], include_in_schema=False)
