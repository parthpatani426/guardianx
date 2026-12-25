# Real-time monitoring and parent ↔ child check-ins

GuardianX keeps two links between the parent console and a child's phone:

* a **family socket** for the console, so the dashboard updates without a reload;
* a **device socket** for the phone, so a request arrives at once instead of on its next poll.

Both use the same rule: the socket carries notifications, and every write goes through
`/v1`. If a socket drops, the REST routes still show the true state.

## Sockets

| Socket | Who opens it | Token |
| --- | --- | --- |
| `GET /v1/ws?token=<user token>&family_id=<id>` | parent console | user token |
| `GET /v1/device/ws?token=<device token>` | Companion app | device token |

Each socket sends `{"type": "ready", ...}` first, then events. The console answers with
`ping` every 25 seconds. A closed socket is reopened by the client after 4 seconds.

Family events: `location`, `geofence_event`, `heartbeat`, `usage`, `session`,
`session_request`, `check_in_request`, `check_in`, `policy_updated`, `policy_ack`,
`command`, `command_ack`, `consent`, `media_grant`, `device_linked`, `device_revoked`,
`presence`.

Device events: `session_request`, `command`, `check_in_request`, `media_grant`,
`revoked`, `ping`.

`presence` tells the console that a phone opened or closed its socket. It is a hint, not
authority: `GET /v1/families/{id}/live` computes presence from the socket plus the last
heartbeat.

## Live board (one call)

```
GET /v1/families/{family_id}/live
```

Returns `server_time`, `presence_window_seconds` (default 120), `watchers` (open console
sockets), `members`, `open_check_ins`, and one row per linked phone:

```json
{
  "id": "…", "label": "Samsung M14 5G", "model": "SM-M146B",
  "presence": {"socket": true, "online": true, "last_seen_at": "…", "seconds_since_seen": 14},
  "battery_pct": 74, "charging": false, "connectivity": "wifi",
  "latest_location": {"lat": 19.07, "lon": 72.87, "accuracy_m": 12.0, "quality": "good"},
  "sessions": {"waiting": 0, "active": 0},
  "open_check_ins": 1
}
```

`online` is true when the phone holds a device socket or sent a heartbeat inside the
presence window. Set `GUARDIANX_PRESENCE_SECONDS` to change the window.

## Catching up after a disconnect

```
GET /v1/families/{family_id}/events?since=<cursor>&limit=100
```

Returns audit rows oldest-first and a new `cursor`. The audit trail already records
pairing, consent, policy, session, command, geofence and check-in actions, so one call
replays everything that matters. Pass the previous cursor to get only newer rows.

## Check-ins: ask the child, get an answer

A check-in is one short question and one short answer. It does not turn on continuous
location sharing: coordinates, when the phone chooses to attach them, are stored on that
check-in only.

1. Parent asks:

```
POST /v1/devices/{device_id}/check-ins
{"prompt": "Where are you right now?", "minutes": 30}
```

One open question per phone: asking again marks the earlier question `expired`. The
phone gets `check_in_request` on its socket, and the console gets the same event.

2. Phone reads its questions:

```
GET /v1/device/check-ins
```

3. Phone answers:

```
POST /v1/device/check-ins
{"request_id": "…", "message": "At school, leaving at 4", "latitude": 19.07, "longitude": 72.87, "accuracy_m": 12}
```

Without `request_id` the reply answers the newest open question. With no open question,
the phone starts its own check-in (for example "I arrived"). The parent console gets a
`check_in` event at once.

4. Parent reads the history:

```
GET /v1/devices/{device_id}/check-ins?limit=20
```

Check-ins also appear in `GET /v1/devices/{device_id}/activity` with kind `check_in`.

## Presence nudge

```
POST /v1/devices/{device_id}/presence
```

Sends `ping` to the phone's socket and reports `socket_open`. The console uses it to tell
"the phone is not connected" from "the phone has not sent data yet".

## Health and database

`GET /health` now runs `SELECT 1` and reports `database.engine` and `database.ok`.
`GET /v1/meta` reports the database engine and the realtime routes, so a client can
discover them.

## Pairing a phone (QR code)

1. The parent opens **Profile → Pair a device**. The console calls
   `POST /v1/enrollment-tokens` and gets `code`, `connect_url` and `qr_svg` (a picture of
the link).
2. The other phone scans the picture (or opens the link), which loads
   `/child?code=GX-…` with the code filled in. That page needs **no parent account**:
the phone pairs itself.
3. The console polls `GET /v1/enrollment-tokens/{id}`, so its dialog moves from
   `waiting` to `phone_joined` to `linked` without a reload.

The link uses `GUARDIANX_PUBLIC_ORIGIN` when set. Otherwise a local (`127.0.0.1`) address
is replaced with this machine's LAN address, which only works when the phone is on the
same network and the server listens on `0.0.0.0`. Camera, screen and microphone capture
need an HTTPS address in the browser.

## Limits of what is real

* A browser cannot hold a socket open with the screen off. For a real child phone the
  Android Companion app must connect `/v1/device/ws` and send heartbeats, or the phone
  shows as offline.
* Push messages (FCM) are not implemented. Without an open socket, the phone learns about
  a request on its next poll.
* Presence is computed on this server. With more than one server instance, each instance
  sees only its own sockets; the database stays the shared truth.
