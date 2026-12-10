# GuardianX

A self-hostable, permission-based family safety and device-management application,
implemented from the GuardianX specification. Android-first in design; this
repository ships the **working platform** — API, database, parent console and a
Companion reference client — that the two Android apps talk to.

GuardianX is an independent open-source design. It does not use, copy or claim any
proprietary parental-control source code, and it never asks for capabilities Android
does not grant ordinary apps.

---

## 1. What actually runs

| Piece | Status | Where |
| --- | --- | --- |
| FastAPI backend (auth, enrollment, telemetry, policies, sessions, audit) | **Working** | `backend/app` |
| PostgreSQL / SQLite persistence with the full spec data model | **Working** | `backend/app/models.py` |
| Parent console (map, screen time, geofences, sessions, permissions, data rights) | **Working** | `web/` |
| Companion reference client (pairing, consent switches, session approval, policies) | **Working** | `web/` → *Companion* |
| Realtime family channel (WebSocket) | **Working** | `backend/app/events.py`, `backend/app/main.py` |
| Live WebRTC media (screen / camera / microphone, device-approved) | **Working** | `backend/app/api_media.py`, `web/media.js` |
| Retention worker, Docker Compose + Caddy deployment | **Working** | `backend/app/retention.py`, `deploy/` |
| Android Parent / Companion apps (Kotlin, Compose) | Not in this repo | see §10 |
| WebRTC media transport, file transfer, DPC enforcement | Not implemented (signalling + consent state only) | see §10 |

The parent console and the Companion client are served by the same process at
`http://127.0.0.1:8000`, which makes the whole loop — enroll, consent, report,
alert, request a visible session, approve it, audit it — demonstrable in one place.

## 2. Quick start

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r backend/requirements.txt   # Windows
# source .venv/bin/activate && pip install -r backend/requirements.txt  # macOS / Linux

cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

There is no demo data, no seeded family and no default password. A new database is empty:
the first person to open the site creates the guardian account on `/register` (or with
Google, or an emailed code), then **Profile → Pair a device** gives a one-time code for a
real phone. Until a phone is paired, every screen says so instead of showing invented
history.

Set a real `GUARDIANX_SECRET` before the first start: the API refuses to boot while the
placeholder from `.env.example` is in use. `GUARDIANX_DEV=1` relaxes that check for a
throwaway local instance and nothing else.

### Sign-in

Three ways in, all issuing the same GuardianX session:

| Method | Needs | Notes |
| --- | --- | --- |
| Email + password | nothing | create the first account on `/register` |
| Google | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth 2.0 + PKCE, server-side; button hidden when unset |
| Emailed 6-digit code | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` | passwordless; tab hidden when unset |
| Password reset | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` | emailed code sets a new password; link hidden when unset |

Every screen is a real URL: `/login`, `/register`, `/dashboard`, `/usage`, `/alerts`,
`/profile`, `/companion`. Setup and security rules: [docs/auth.md](docs/auth.md).

To try the device side: **Profile → Pair a device →** copy the code **→ Companion →
enter the code → Approve & link**. Then enable *Location sharing* and press
*Simulate movement*; the map on the Home tab updates live over the WebSocket.

## 3. Architecture

```
 Parent console (web)  ─┐                        ┌─ PostgreSQL / SQLite
                        ├── HTTPS + WebSocket ───┤
 Companion client ──────┘        FastAPI         └─ audit, retention, policies
                                     │
                     ┌───────────────┼────────────────┐
              auth & family     ingestion        session broker
              enrollment        location/usage   consent + audit
```

* **REST is the source of truth.** WebSocket messages are hints to refetch.
* **Every request is authorized against a family membership and a device link.**
  Guessing a UUID returns `404`, never data.
* **The Companion writes, the parent reads.** Only a device credential can change
  consents or approve a session; only a user token can create policies.
* **Media never touches the server.** Sessions carry state, purpose, expiry and
  audit — no frames, no recordings.

## 4. Data model

`users`, `families`, `family_members`, `devices`, `device_links`, `device_tokens`,
`enrollment_tokens`, `consents`, `locations`, `geofences`, `geofence_state`,
`geofence_events`, `usage_open_sessions`, `usage_daily`, `app_catalog`, `policies`,
`policy_acks`, `notifications`, `media_sessions`, `device_commands`, `audit_events`.

UUID primary keys, naive-UTC timestamps, foreign keys, and the indexes the spec
recommends (`locations(device_id, captured_at DESC)`, `usage_daily(device_id,
local_date)`, `geofence_events(device_id, occurred_at DESC)`, …).

## 5. Algorithms (all implemented, all tested)

**Pairing** — 60-bit one-time code, only its SHA-256 stored, 15-minute expiry,
single use, device-side approval before any credential exists, replay rejected,
revocation invalidates the device token immediately.

**Location ingestion** — range validation, dedupe by event id, quality gates
(`good` / `low_accuracy` / `stale` / `invalid`), points labelled rather than
silently “fixed”, and no geofence evaluation for untrustworthy fixes.

**Geofences** — Haversine distance with a 50 m hysteresis band and 90 s dwell.
State only changes on a *confirmed* transition, and the first-ever observation is
recorded without alerting. Boundary jitter cannot produce duplicate alerts.

**Route history** — ordered by capture time, duplicates and invalid coordinates
removed, split into segments at >15 min gaps or >3 km jumps, distance summed per
segment, gaps reported instead of interpolated.

**Usage** — the Companion uploads foreground/background events; the backend pairs
them (across uploads, via `usage_open_sessions`), bounds abandoned sessions, and
splits intervals at **local** midnight before aggregating into `usage_daily`.

**Policy evaluation** — disabled → allow; essential dialer/settings allowlist →
allow; schedule window → recommend block; bedtime → recommend block; per-app
limit → recommend block; daily device budget → recommend block. Every answer
carries `reasons`, `enforcement: "policy_recommendation"` and a note that a
standard app cannot force-stop another app.

**Notifications** — metadata only by default: package, category, timestamp. Titles
are trimmed only in `title_only` mode and never stored in `metadata_only`. Pause
switch, per-app allowlist and retention are enforced server-side.

**Sessions** — `WAITING_FOR_DEVICE → ACTIVE → STOPPED/REVOKED`, or `DENIED` /
`EXPIRED`. Two-minute approval window, maximum duration, one session at a time,
visible device-side state, idempotent stop, audit for request/approve/deny/stop.

**Standing access** — the phone can approve a capability **once** instead of answering
every request: bounded (`hours`, or "until I switch it off", ≤ 168 h) and capped per
session. Only a device credential can create one, the consent switch stays
authoritative (switching sharing off makes the grant inert immediately), and either the
phone or a guardian can revoke it, which also ends any live session that used it.
Screen capture keeps Android's own MediaProjection dialog per capture — that is a
platform requirement no app can bypass. See `docs/standing-access.md`.

## 6. API

All routes are under `/v1`. Interactive docs: `/api/docs` (OpenAPI at
`/api/openapi.json`).

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/auth/register`, `/auth/login` | account + session |
| POST | `/auth/password/reset`, `/auth/password/reset/confirm` | emailed reset code, then a new password |
| GET | `/auth/me` | user and families |
| POST | `/families` | create family |
| GET | `/families/{id}/dashboard` | devices, latest fixes, alerts |
| POST | `/enrollment-tokens` | mint a one-time pairing code |
| POST | `/devices/enroll` | redeem code (pending device) |
| GET | `/devices/enroll/{id}` | review screen for the Companion |
| POST | `/devices/enroll/{id}/decision` | approve → device credential / reject |
| GET | `/devices`, `/devices/{id}` | registry and health |
| DELETE | `/devices/{id}/link` | revoke link + credentials |
| POST | `/consents` | *device* changes a consent category |
| POST | `/locations` | *device* uploads points |
| GET | `/devices/{id}/locations` | route, segments, fence states |
| POST | `/device/usage/events` | *device* uploads usage events |
| GET | `/devices/{id}/usage?day=` | summary, 7-day trend, limits |
| GET | `/devices/{id}/screen-time/evaluate?package=&at=` | policy decision |
| GET/PUT | `/devices/{id}/policies[/{type}]` | versioned policy config |
| POST | `/device/policies/{id}/ack` | *device* applies a version |
| GET/POST/PATCH/DELETE | `/geofences[/{id}]` | places |
| GET | `/families/{id}/geofence-events` | confirmed transitions |
| POST | `/media-sessions` | request a visible session |
| GET | `/media-sessions/{id}` | session state |
| GET | `/media-sessions/{id}/ice` | per-session ICE/TURN credentials |
| WS | `/media-sessions/{id}/ws` | SDP/ICE relay (ACTIVE sessions only) |
| POST | `/media-sessions/{id}/decision` | *device* approve/deny (optionally `remember_hours`) |
| GET/POST | `/device/media-grants` | *device* list / approve a capability once |
| DELETE | `/device/media-grants/{capability}` | *device* switch standing access off |
| GET | `/devices/{id}/media-grants` | guardian visibility of standing access |
| DELETE | `/devices/{id}/media-grants/{capability}` | guardian revokes standing access |
| POST | `/media-sessions/{id}/stop` | either side stops |
| POST | `/devices/{id}/commands` | lock reminder / pause / add time |
| GET | `/families/{id}/audit`, `/devices/{id}/audit` | accountability |
| GET | `/families/{id}/export` | data export (JSON) |
| DELETE | `/families/{id}/data?confirm=` | delete stored family data |
| WS | `/v1/ws?token=&family_id=` | family-scoped live events |

## 7. Security & privacy

* PBKDF2-SHA256 (260k iterations, per-user salt); minimum 8 characters.
* Signed bearer tokens with expiry; device credentials are separate, hashed at
  rest and revoked on unlink.
* Object-level authorization on every device/family route; cross-family reads
  return `404`.
* Rate limits on login, registration, enrollment, pairing decisions and session
  requests (in-process; use one worker or a shared limiter when scaling out).
* Consent gates fail closed: no location without `location` consent, no usage
  without `usage`, no notifications without `notifications`.
* Notification bodies and media are never stored; titles redacted by default.
* Audit events for enrollment, consent changes, policy updates, session
  request/approve/deny/stop, exports and deletions.
* Retention (`python -m app.retention`): location 14 d, notification metadata 7 d,
  audit 180 d, terminal sessions 30 d, stale pairing tokens 1 d — all configurable.
* CSP, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `no-store` on `/v1`.
* Users can pause sharing (any category), revoke a device, export and delete data.

Deploy behind TLS (see `deploy/Caddyfile`), set a real `GUARDIANX_SECRET`, keep
PostgreSQL internal, and back up the database **encrypted** — a location history is
sensitive personal data. Obtain guardian authorization and check local
child-protection/privacy law before real use; this README is not legal advice.

## 8. Testing

```bash
cd backend
python tests/smoke.py          # API + authorization
python tests/google_auth.py    # Google OAuth 2.0 + PKCE against a stub identity provider
python tests/otp_auth.py       # emailed sign-in codes against a local SMTP sink
python tests/media_grants.py   # standing access: grant, auto-approve, revoke, consent gate
python tests/media_signal.py   # WebRTC signalling: auth, SDP/ICE relay, teardown
```

Every suite starts its own server on a free port with a fresh database, so the runs need
no credentials and never touch your data. Pass a base URL (`python tests/smoke.py
http://127.0.0.1:8000`) to run the same checks against a server that is already up.

199 checks (67 + 37 + 37 + 35 + 23) covering sign-in, dashboard, pairing (expiry/replay/one-time), consent
gating, location quality gates, geofence dwell (single ENTER, no duplicate while
inside, dedupe, impossible coordinates), midnight usage splitting, policy
versioning + acknowledgement + evaluation, notification redaction, the full media
session lifecycle, audit trail, revocation and export.

## 9. Deployment

```bash
cp .env.example .env          # set GUARDIANX_SECRET and GUARDIANX_DOMAIN
cd deploy
docker compose --env-file ../.env up -d --build
```

Then open the site and create the first guardian account. There is nothing to seed.

Caddy terminates TLS and proxies to the app; only 80/443 are published and
PostgreSQL is never exposed. Nightly retention:

```
15 3 * * * docker compose -f /srv/guardianx/deploy/docker-compose.yml --profile jobs run --rm retention
```

Backup/restore:

```bash
docker compose exec db pg_dump -U guardianx guardianx | gpg -c > guardianx-$(date +%F).sql.gpg
gpg -d guardianx-2026-11-27.sql.gpg | docker compose exec -T db psql -U guardianx guardianx
```

## 10. Live media (WebRTC)

Screen, camera and microphone sessions use a real peer-to-peer WebRTC transport.
The backend is a **signalling server only**: it relays SDP offers/answers and ICE
candidates for a session that the Companion has already approved, then gets out of
the way. Frames never reach the server, are never written to disk and are never
logged. `GET /v1/media-sessions/{id}/ice` hands each peer short-lived TURN
credentials (coturn `use-auth-secret`) so relayed connections are per-session and
self-expiring.

How a live view works:

1. Parent requests a capability on a device — **Request** on the dashboard or the Alerts
   page (`POST /v1/media-sessions`).
2. The Companion shows the purpose, capability and duration, and the user approves
   (or denies) it. Unapproved sessions cannot open a signalling channel at all.
3. Both peers open `/v1/media-sessions/{id}/ws`. Authorization is per session: a
   family member becomes the `viewer`, the session's own device becomes the
   `sharer`; a stranger's token is refused.
4. The sharer captures with an explicit user action — `getDisplayMedia` for screen,
   `getUserMedia` for camera/microphone — and sends an offer. The viewer answers.
   ICE candidates are exchanged (and buffered until the remote description exists).
5. The Companion card shows a live preview plus the browser's own persistent
   capture indicator; stopping the track, ending the session, expiring the timeout
   or revoking the device all close the peer connection immediately.

Media is also hard-capped: two minutes to approve, a maximum session duration,
concurrency of one session per device, and an audit record for channel open/close.

**Networks.** Direct connections work on most home/mobile networks via STUN. When
both sides sit behind symmetric NAT or a corporate firewall, a relay is required —
start `coturn` (`docker compose --profile turn up -d`), open 3478/udp+tcp and
49160-49200/udp, and set `GUARDIANX_TURN_URL` + `GUARDIANX_TURN_SECRET`. The UI says
so explicitly if ICE fails rather than silently showing a black frame.

**Browser capture needs a secure context.** `getUserMedia` and `getDisplayMedia`
only work on `https://` or `http://localhost` — deploying behind the included Caddy
config satisfies this. In the browser Companion, “Share screen” opens the browser's
own picker: that dialog *is* the device-side consent, and the OS/browser keeps its
capture indicator visible for the whole stream.

**Repeat access without repeated prompts.** A phone can pre-approve a capability in the
Companion (*Remember my approval*), so a covered request creates an `ACTIVE`, audited
session immediately (`auto_approved`) instead of a waiting request; the Companion then
starts camera/microphone capture itself, and for the screen posts "access already
approved — tap to start" so Android's own MediaProjection dialog still authorises that
capture. Revoking from either side ends a live session at once. Details, API table and
the Android limitation matrix: `docs/standing-access.md`.

**Android.** The Kotlin apps in `android/` implement this same protocol: screen via
`MediaProjection` (fresh system consent per session), camera via CameraX, and the
microphone through WebRTC's audio device module (which owns an `AudioRecord`), all
behind foreground services with a persistent notification and a Stop action. See
`android/README.md` for the pairing flow, build steps and the capture details. Media is live-only: recording is deliberately not implemented, since
stored recordings of a child's surroundings are the highest-risk artifact in this
product category.

## 11. Android boundaries (deliberately not faked)

This build implements the server protocol, the algorithms and the UX; it does not
pretend to have Android capabilities a browser cannot have.

* No stealth install, hidden camera/microphone, covert screen capture, credential
  collection or unrestricted file access — these are out of scope by design.
* Screen/camera/microphone sessions require a visible Companion activity, a
  device-side approval and Android's own MediaProjection/permission dialogs. The
  backend only stores request state, purpose, duration and audit.
* App blocking is a **recommendation** the Companion surfaces. Hard enforcement
  needs `DevicePolicyManager` on a device-owner managed phone.
* A Kotlin/Compose Companion would implement this same API: `FusedLocationProvider`
  + a foreground service for `/locations`, `UsageStatsManager` + paired events for
  `/device/usage/events`, `NotificationListenerService` for `/device/notifications`,
  Storage Access Framework for user-picked files, WorkManager for bounded upload
  retries with event ids.
* WebRTC transport, the system file picker flow and DPC provisioning are the next
  slices; the session broker and consent model they plug into are already here.

## 12. Spec phase status

| Phase | Status |
| --- | --- |
| 0 Foundation (API skeleton, schema, compose) | done |
| 1 Identity & family isolation | done |
| 2 Enrollment, credentials, unlink | done |
| 3 Location ingestion, map, history | done |
| 4 Geofences (hysteresis, dwell, alerts) | done |
| 5 Usage onboarding contract + daily aggregation | done (server + reference client) |
| 6 Policies, versioning, acknowledgement | done |
| 7 Notification metadata, filters, redaction, retention | done |
| 8 File transfer (SAF) | backend policy only, no picker UI |
| 9 Screen share | WebRTC screen stream, device-approved |
| 10 Camera/audio | WebRTC camera/microphone streams, live only (no recording) |
| 11 DPC management | not implemented (capability table documented) |
| 12 Hardening | authz, rate limits, retention, CSP, audit, export/delete, smoke suite |

## 13. Layout

```
backend/app/{main,config,db,models,schemas,deps,security,events,api_*}.py
backend/app/services/{geo,usage,policy,provisioning}.py
backend/app/{seed,retention}.py
backend/tests/{smoke,media_grants,media_signal}.py
backend/app/{media_grants,migrate}.py
docs/standing-access.md
web/{index.html,styles.css,app.js,map.js,media.js}
android/core/          shared API client, signalling and WebRTC session
android/companion/     child-phone app: pairing, requests, screen/camera/mic capture
deploy/{Dockerfile,docker-compose.yml,Caddyfile}
.env.example
```

## 14. Licence

Choose deliberately before publishing: Apache-2.0 for broad reuse, or AGPL-3.0 if
modified network deployments must stay open. Add `LICENSE`, `NOTICE` and
third-party notices (OpenStreetMap data is ODbL and needs attribution — the map
renders it). No signing keys, secrets or personal data belong in the repository.
