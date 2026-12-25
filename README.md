# GuardianX

A self-hostable, permission-based family safety and device-management application,
implemented from the GuardianX specification. GuardianX has **two websites** that work
together: the **Parent site** watches, and the **Child site** runs on the monitored
device and shares only what its user switches on. The API and database sit behind
them. Optional Android apps for the same protocol are in `android/`.

GuardianX is an independent open-source design. It does not use, copy or claim any
proprietary parental-control source code, and it never asks for capabilities Android
does not grant ordinary apps.

---

## 1. What actually runs

| Piece | Status | Where |
| --- | --- | --- |
| FastAPI backend (auth, enrollment, telemetry, policies, sessions, audit) | **Working** | `backend/app` |
| PostgreSQL / SQLite persistence with the full spec data model | **Working** | `backend/app/models.py` |
| **Parent site** (map, screen time, geofences, live views, permissions, data rights) | **Working** | `web/` → `/parent` |
| **Child site** (pairing, consent switches, location sharing, session approval, live capture) | **Working** | `web/` → `/child` |
| Realtime family channel (WebSocket) | **Working** | `backend/app/events.py`, `backend/app/main.py` |
| Live WebRTC media (screen / camera / microphone, device-approved) | **Working** | `backend/app/api_media.py`, `web/media.js` |
| Retention worker, Docker Compose + Caddy deployment | **Working** | `backend/app/retention.py`, `deploy/` |
| GuardianX Parent app — optional native client (Kotlin, Compose) | **Working** | `android/parent` |
| GuardianX Child app — optional native client (Kotlin, Compose) | **Working** | `android/companion` |
| File transfer and DPC enforcement | Not implemented | see §12 |

Both websites are served by the same process at `http://127.0.0.1:8000`:

* **Parent site** — `/parent` (sign in, pair a child device, map, live views).
* **Child site** — `/child` (open on the child's device; works without a parent account).

The old `/companion` address still opens the Child site.

## 2. Quick start

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r backend/requirements.txt   # Windows
# source .venv/bin/activate && pip install -r backend/requirements.txt  # macOS / Linux

cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/parent> for the Parent site, or <http://127.0.0.1:8000/child> for the Child site.

There is no demo data, no seeded family and no default password. A new database is empty:
the first person to open the site creates the guardian account on `/register` (or with
Google, or an emailed code), then **Profile → Pair a child device** shows a **QR code**, a
one-time code and a Child site link. Until a child device is paired, every screen
says so instead of showing invented history.

Set a real `GUARDIANX_SECRET` before the first start: the API refuses to boot while the
placeholder from `.env.example` is in use. `GUARDIANX_DEV=1` relaxes that check for a
throwaway local instance and nothing else.

### Sign-in

Three ways in, all issuing the same GuardianX session:

| Method | Needs | Notes |
| --- | --- | --- |
| Email + password | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` for sign-up | `/register` emails a 6-digit code and creates the account after the code is entered; each email can have one account |
| Google | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth 2.0 + PKCE, server-side; button hidden when unset |
| Emailed 6-digit code | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` | passwordless; tab hidden when unset |
| Password reset | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` | **Forgot your password?** emails a code that sets a new password |

Every screen is a real URL: `/login`, `/register`, `/parent`, `/dashboard`, `/usage`,
`/alerts`, `/profile`, `/child`. Setup and security rules: [docs/auth.md](docs/auth.md).

To connect a child device: on the Parent site open **Profile → Pair a child device**,
then either scan the QR code with the child device's camera, open the shown link on it,
or type the code at `/child`. The dialog follows the link by itself and says when the
child device is waiting for approval. Approve on the child device, then switch on
**Share my location** on the Child site (and allow location in the browser). The map
on the Parent site moves as the child device reports real positions over the WebSocket.
Screen, camera and microphone capture on the Child site is real browser capture.

**Reaching the child device.** A link that says `127.0.0.1` works only on this computer,
so the QR picture uses this machine's LAN address. The child device must be on the same
network, and the server must listen on it: `--host 0.0.0.0`. For use over the internet,
run `./tools/tunnel.sh` (see section 9) or set `GUARDIANX_PUBLIC_ORIGIN` to the HTTPS
address (the included Caddy config does this).
Browser location, camera, microphone and screen capture need HTTPS — a plain local HTTP
link cannot turn them on, and the site says so instead of failing silently.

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
revocation invalidates the device token immediately. The console draws the same code as
a QR picture (`segno`, SVG data URI, no external request) and a `/companion?code=` link,
then polls the status route until the phone joins and approves.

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
| POST | `/auth/register`, `/auth/login` | account + session (direct register kept for API clients) |
| POST | `/auth/register/code`, `/auth/register/confirm` | emailed verification code, then a verified account + session |
| POST | `/auth/password/reset`, `/auth/password/reset/confirm` | emailed reset code, then a new password |
| GET | `/auth/me` | user and families |
| POST | `/families` | create family |
| GET | `/families/{id}/dashboard` | devices, latest fixes, alerts |
| POST | `/enrollment-tokens` | mint a one-time code, QR picture and Companion link |
| GET | `/enrollment-tokens/{id}` | follow that code: waiting / phone joined / linked / expired |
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
python tests/live.py           # sockets, pairing QR + status, check-ins, camera-with-sound
```

Every suite starts its own server on a free port with a fresh database, so the runs need
no credentials and never touch your data. Pass a base URL (`python tests/smoke.py
http://127.0.0.1:8000`) to run the same checks against a server that is already up.

233 checks (67 + 37 + 37 + 35 + 23 + 34) covering sign-in, dashboard, pairing (QR, live status, expiry/replay/one-time), consent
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

### Run it from this laptop, reachable on the internet (HTTPS tunnel)

A phone browser needs an HTTPS address for camera, microphone and screen capture.
This laptop can serve the site and a free Cloudflare quick tunnel can give it a public
HTTPS address, with no account, no domain and no router ports.

1. Start the server:

```bash
cd backend && ../.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 \
  --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1
```

`--proxy-headers` lets the server learn from the tunnel that the outside request is
HTTPS, so the pairing link it builds starts with `https://`.

2. In a second terminal, start the tunnel:

```bash
./tools/tunnel.sh
```

The script downloads `cloudflared` on the first run, checks that the server answers,
then prints a line like `https://quiet-marble-otter.trycloudflare.com`.

3. Open that address on the phone. The pairing screen and QR code use it by
themselves: the phone link is `https://<tunnel>/companion?code=…`, which is a
secure address, so capture works.

Notes:

* Keep both terminals open. The site stops when either one stops, and the address
  changes on every start. `GUARDIANX_PUBLIC_ORIGIN=https://<tunnel>` pins the address
  (needed for Google sign-in, which needs a fixed redirect URI).
* A quick tunnel is for testing, with no uptime promise and a 200 in-flight request
  limit. For something a family uses every day, run the compose stack below on an
always-on machine, or use a named Cloudflare Tunnel with your own domain so the
address never changes.
* Anyone with the address reaches the sign-in page. Close registration once the
  accounts exist: `GUARDIANX_ALLOW_REGISTRATION=0`, then restart.
* The server reads the tunnel's forwarded protocol, so links become `https://` on
  their own. Do not start it with `--host 0.0.0.0` when a tunnel is used; keep it on
  `127.0.0.1` so the plain port is not exposed on your network.

### Using a hosted Postgres (Supabase or similar)

Paste the provider's connection string into `GUARDIANX_DATABASE_URL`. The app creates
its tables on first start, so there is no SQL to run and nothing to seed.

* Use the **pooler** host (`aws-0-<region>.pooler.supabase.com`), not
  `db.<project-ref>.supabase.co`: the direct host has an IPv6 address only, so it
  fails on networks without IPv6. The pooler user is `postgres.<project-ref>`.
* Percent-encode the password (`@` becomes `%40`).
* A plain `postgres://` URL is accepted — the driver is chosen for you — and TLS is
  switched on automatically for any host that is not local.
* Copy existing data from a local SQLite file once:
  `cd backend && python tools/copy_sqlite_to_postgres.py`. Tables that already hold
  rows are skipped, so a second run changes nothing.
* Start from zero at any time, keeping the tables: stop the app, then run
  `cd backend && python tools/reset_data.py --yes`. It removes every row from every
  table in whatever database `GUARDIANX_DATABASE_URL` names, and it prints what it
  deleted. (Stop the app first: its open requests hold the table locks.)
  `GET /health` shows `database.ok` so a monitor notices a broken link.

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

**Camera or screen with sound.** A session type can carry picture and sound together:
`camera_rear_mic`, `camera_front_mic` and `screen_mic` send one stream with the camera (or
screen) track plus the phone's own microphone, so the parent sees and hears the room. The
viewer starts muted, because browsers block audio until a tap, and shows **Turn on sound**
when the session has audio. A standing grant for a combined type needs both halves
(camera *and* microphone), so a missing permission sends the request to the phone instead
of starting a silent session.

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

## 11. Real-time monitoring and check-ins

A parent console and a child's phone stay connected in two ways, and both fall back to
plain REST when a socket drops:

* `GET /v1/ws?token=<user token>&family_id=<id>` — the console's family socket.
* `GET /v1/device/ws?token=<device token>` — the phone's own socket, so a command, a
  session request or a check-in arrives at once instead of on its next poll.
* `GET /v1/families/{id}/live` — one snapshot of the whole family: presence, battery,
  last location, waiting sessions and open check-ins.
* `GET /v1/families/{id}/events?since=<cursor>` — replay of the audit trail for the time
  a socket was closed.
* `POST /v1/devices/{id}/check-ins` and `POST /v1/device/check-ins` — the parent asks a
  short question, the phone answers with text and, only if it chooses, one position.
  Answering never switches on continuous location sharing.

Presence means "a socket is open, or a heartbeat arrived inside
`GUARDIANX_PRESENCE_SECONDS` (default 120)". Full protocol: [docs/realtime.md](docs/realtime.md).

### Roles: which side is the parent

The account that signs in to the Parent site is the **parent**. The device that redeems
a pairing code on the Child site is the **child device** (`relationship_label` defaults
to "Child device"). The parent asks; the child device decides. A parent cannot switch on
location, camera, microphone or screen sharing on the child device — only its user can.

### Two platforms: Parent site and Child site

The two platforms of GuardianX are websites:

* **Parent site** (`/parent`) watches. It creates the account or signs in, shows a
  one-time code on **Pair a child device**, draws the child's real position on an
  OpenStreetMap map, and requests live camera, screen or microphone views.
* **Child site** (`/child`) runs on the monitored device in its browser. It redeems
  that code, switches location and media sharing on or off, shares the browser's real
  position while **Share my location** is on, and answers each live request.

Both sites use the same `/v1` API. The Android apps (`android/parent`,
`android/companion`) are optional native clients for the same protocol; see
`android/README.md`.

### Live map of the child device

`POST /v1/locations` (device token, needs `location` consent) is the only source of the
map. The Android Companion has a **Share my location** switch; while it is on, the
foreground service reads the newest fix from the platform `LocationManager` (no Play
Services needed) about every 20 s and sends it once. The Home tab draws those points on
OpenStreetMap tiles, follows the newest one until you drag the map, and updates over the
family WebSocket (with a 15 s poll when the socket is down). An upload also publishes a
`location` event, which refreshes the live board and the geofence state machine.

No location is uploaded while the switch is off, and `403` is the answer if a phone tries.

### Live monitoring from the Home tab

The **Live monitoring** card has one tile per option: back camera, front camera, screen and
microphone, plus a **Live map** row that centres the map. A tile opens the request form with
that option already selected, so the phone still takes the decision and shows the request
on its screen. When a session is open the card also shows **Watch live** and **End session**.
The phone must start sharing itself; the parent cannot turn the camera on.

## 12. Android boundaries (deliberately not faked)

This build implements the server protocol, the algorithms and the UX; it does not
pretend to have Android capabilities a browser cannot have.

* No stealth install, hidden camera/microphone, covert screen capture, credential
  collection or unrestricted file access — these are out of scope by design.
* Screen/camera/microphone sessions require a visible Companion activity, a
  device-side approval and Android's own MediaProjection/permission dialogs. The
  backend only stores request state, purpose, duration and audit.
* App blocking is a **recommendation** the Companion surfaces. Hard enforcement
  needs `DevicePolicyManager` on a device-owner managed phone.
* The Android Companion sends positions through the platform `LocationManager` from a
  foreground service of type `dataSync|location`, so the map has real data. Still to
  build on the device side: `UsageStatsManager` for `/device/usage/events`,
  `NotificationListenerService` for `/device/notifications`, Storage Access Framework
  for user-picked files.
* WebRTC transport, the system file picker flow and DPC provisioning are the next
  slices; the session broker and consent model they plug into are already here.

## 13. Spec phase status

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
| 10 Camera/audio | WebRTC camera + microphone streams (also together), live only (no recording) |
| 11 DPC management | not implemented (capability table documented) |
| 12 Hardening | authz, rate limits, retention, CSP, audit, export/delete, smoke suite |

## 14. Layout

```
backend/app/{main,config,db,models,schemas,deps,security,events,api_*}.py
backend/app/services/{geo,usage,policy,provisioning}.py
backend/app/{seed,retention}.py
backend/tests/{smoke,live,media_grants,media_signal}.py
backend/app/{media_grants,migrate}.py
backend/tools/{reset_data,copy_sqlite_to_postgres}.py
docs/standing-access.md
docs/realtime.md
web/{index.html,styles.css,app.js,map.js,media.js}   Parent site + Child site
android/core/          shared API client, signalling and WebRTC session
android/parent/        GuardianX Parent: account, pairing, live map, live view
android/companion/     GuardianX Child app: pairing, requests, location, screen/camera/mic capture
deploy/{Dockerfile,docker-compose.yml,Caddyfile}
.env.example
```

## 15. Licence

Choose deliberately before publishing: Apache-2.0 for broad reuse, or AGPL-3.0 if
modified network deployments must stay open. Add `LICENSE`, `NOTICE` and
third-party notices (OpenStreetMap data is ODbL and needs attribution — the map
renders it). No signing keys, secrets or personal data belong in the repository.
