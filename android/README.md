# GuardianX Android apps — the two platforms

GuardianX is two apps, one per side of the family link:

| Module | App | Platform |
| --- | --- | --- |
| `:core` | shared library | HTTP client, wire models, signalling socket, WebRTC session, CameraX capturer |
| `:parent` | **GuardianX Parent** | the parent platform: creates the account, pairs the child phone, shows the live map, requests and watches live views |
| `:companion` | **GuardianX Child** | the monitored phone: redeems the code, sends its real position, receives requests, captures screen / camera / microphone |

The child phone is monitored by the parent app. The server relays SDP/ICE for a session
the child phone has approved and never sees media. Nothing is recorded on either device.
The module is still named `companion` and its package stays `app.guardianx.companion`;
only the user-visible app name is GuardianX Child.

## Build

Requirements: JDK 17+ (21 works), Android SDK 34, Gradle 8.7.

```bash
# from android/
./gradlew :companion:assembleDebug :parent:assembleDebug
# APKs land in companion/build/outputs/apk/debug/ and parent/build/outputs/apk/debug/
```

The Gradle **wrapper jar is not committed** (it is a binary). Either open this
folder in Android Studio, which provisions the wrapper, or run `gradle wrapper`
once with a local Gradle 8.7 install. `gradle/wrapper/gradle-wrapper.properties`
already pins the version.

Both APKs are built pointing at the machine that built them. The host comes from
`gradle.properties`:

```properties
guardianx.serverHost=192.168.29.9
```

so a physical phone on the same network works on first run. Override it per build
with `-Pguardianx.serverHost=192.168.1.20`, or just edit the **Server URL** field on
the first screen of either app. `10.0.2.2` is the fallback, which is the host as
seen from the Android emulator.

The server must also listen beyond loopback, or no phone can reach it:

```bash
cd backend
../.venv/Scripts/python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

The first time it binds, Windows Firewall asks whether to allow Python on private
networks — allow it, otherwise the phone gets a connection timeout. Verify from the
phone before blaming the app:

```bash
adb shell "echo open | toybox nc -w 3 192.168.29.9 8000"
# expect: HTTP/1.1 400 Bad Request  (uvicorn answering = the path works)
```

Cleartext HTTP is enabled for local development only; production must use HTTPS,
which also keeps the device token off the wire in clear text.

## Parent platform: account, pairing, live map

**GuardianX Parent** is self-contained; the web console is not needed.

1. First run: choose **Create account**, give your name, family name, email and a
   password (8 characters or more), or **Sign in** to an account you already made.
2. Tap **Pair a child device**. The app asks the server for a one-time code and shows
   it in large text. It follows the code by itself and says when the child phone has
   found it and when the link is complete. **New code** makes another one.
3. The child card shows the phone's model, online state, battery and its newest real
   position on an OpenStreetMap map: a blue marker, a circle for the reported accuracy,
   drag to move, **+** / **−** to zoom, **Centre on child** to follow again. The maps
   need internet access to `tile.openstreetmap.org`. If the child phone has not turned
   on **Share my location**, the card says so and draws no map.
4. **Request live view** opens the request form for all seven session types, then shows
   **Watch live** after the child phone approves.

## Pairing (two-sided)

1. Parent, in the Parent app: **Pair a child device** (or in the web console:
   Profile → **Pair a device**). Copy the one-time code.
2. Child app: tap **Continue**, paste the code → the app redeems it and shows
   `Join <masked family>?`
3. Child app: **Approve link** → the server issues a device token, stored in the
   app's private preferences. The Parent app sees the new device and its position
   without a manual refresh.

A parent can revoke the link at any time; the child app notices on its next poll and
drops its credentials.

## Live view, end to end

| Step | Child app | Parent app | Server |
| --- | --- | --- | --- |
| 1 | polls `GET /v1/device/session-requests` (3 s while a request or session is open, 15 s when idle) | `POST /v1/media-sessions` `{device_id,type,purpose,duration_minutes}` | session `WAITING_FOR_DEVICE`, 2 min to answer |
| 2 | notification + in-app card with purpose, capability and duration | sees "waiting for approval" the same second, over `WS /v1/ws` | — |
| 3 | **Approve** → `POST /v1/media-sessions/{id}/decision` | — | session `ACTIVE`, audited |
| 4 | **Start sharing** → system consent → `ShareService` | **Watch live** → `LiveViewActivity` | — |
| 5 | opens `WS /v1/media-sessions/{id}/ws?token=…` as `sharer` | opens the same socket as `viewer` | relays `offer`/`answer`/`ice`/`bye` only |
| 6 | `MediaProjection` or CameraX capture; **offers when the viewer joins** | answers, renders the remote track | `joined` then `peer_joined` |
| 7 | stop button, notification Stop action, timeout, revocation, or parent leaving | back / Stop | closes the room, records `media.channel_closed` |

Neither side can be caught out by ordering: the device only sends an SDP offer once
the server has told it a viewer is in the room (`peer_joined`), so opening the live
view *after* starting to share still connects. If the viewer reconnects — a rotated
screen, a backgrounded app — the device rebuilds its peer connection and offers
again instead of leaving a dead offer behind.

Roles are enforced server-side: a family member is always the viewer, the session's
own device is always the sharer, and a stranger's token is refused.

## Session types

| Type | Sends | Consent switches | Permission request |
| --- | --- | --- | --- |
| `screen` | screen picture | screen | system screen-cast dialog |
| `screen_mic` | screen picture + microphone | screen + microphone | screen-cast dialog + `RECORD_AUDIO` |
| `camera_front` | front camera picture | camera | `CAMERA` |
| `camera_rear` | back camera picture | camera | `CAMERA` |
| `camera_front_mic` | front camera picture + microphone | camera + microphone | `CAMERA` + `RECORD_AUDIO` |
| `camera_rear_mic` | back camera picture + microphone | camera + microphone | `CAMERA` + `RECORD_AUDIO` |
| `microphone` | microphone only | microphone | `RECORD_AUDIO` |

A `_mic` session adds WebRTC's audio track to the same peer connection as the picture,
so the parent sees and hears the room in one stream. The microphone comes from WebRTC's
audio device module (echo cancellation and noise suppression included). `ShareService`
declares every foreground type the capture uses — for example
`mediaProjection | microphone` for `screen_mic` and `camera | microphone` for a
camera-with-sound session — because Android rejects a capture without its type.

## Standing access (approve once, not every time)

The Companion has a **Remember my approval** card with one switch per capability
(screen, camera, microphone). Turning it on calls `POST /v1/device/media-grants` with
`hours = 0`, meaning *until I switch it off*, and a per-session cap (5 min) so standing
access never becomes an open stream.

With a grant in place the parent's next request is approved by the server itself
(`status: ACTIVE`, `auto_approved: true`, audited as `session.auto_approved`):

| Capability | What the Companion does when the request arrives |
| --- | --- |
| camera | starts `ShareService` immediately — visible foreground notification with a Stop action |
| microphone | same, audio-only session |
| screen | posts "access is already approved — tap Start sharing", because `MediaProjection` must be launched from an Activity and Android asks for its own consent every capture |

A camera-with-sound request needs **both** the camera and the microphone grant. With
only one of them the server sends it as a normal request, so the phone user decides
instead of a silent session starting. A screen-with-sound request follows the screen
rule: a notification invites the user to tap Start sharing.

Safety properties kept in code: the grant is only available when that capability's
consent switch is on (switching sharing off makes it inert instantly), switching it off
in *Remember my approval* — or a guardian pressing **Revoke** in the console — closes a
live session, and the phone records sessions it stopped itself (`CompanionState.stopped`)
so the poller never auto-restarts one the user just ended.

## How capture is implemented

**Screen** — `MediaProjection` consent is requested per session by
`MediaProjectionManager.createScreenCaptureIntent()`, and the result is passed to
`ShareService`, which calls `startForeground(..., FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)`
*before* creating the projection (Android 14 requires that order). WebRTC's
`ScreenCapturerAndroid` drives the virtual display. The media-projection foreground
notification and the system screen-cast indicator stay visible for the whole session.

**Camera** — `CameraXVideoCapturer` (in `:core`) binds an `ImageAnalysis` use case
with `OUTPUT_IMAGE_FORMAT_YUV_420_888`, converts each frame to I420 with
stride-aware copies, and hands it to WebRTC's capturer observer at 1280×720 / 20 fps.
Front and rear are separate session types.

**Picture and sound together** — for the `_mic` types `LiveSession` adds an audio track
next to the video track and offers both in one stream; `LiveSession(withAudio = true)`
is the only switch the Companion sets. The parent app already plays the remote audio
track, so no viewer change was needed.

**Microphone** — audio capture uses WebRTC's audio device module
(`JavaAudioDeviceModule`), which owns an `AudioRecord` instance internally and adds
echo cancellation and noise suppression. A hand-rolled `AudioRecord` loop feeding
the encoder was deliberately not used: it would lose AEC/AGC, drift against the
codec clock, and be worse for the person on the other end. If you need a custom
capture path anyway, implement `AudioDeviceModule` and pass it to
`PeerConnectionFactory.Builder` in `core/src/main/kotlin/app/guardianx/core/WebRtc.kt`.

**Foreground services**

- `MonitoringService` (`dataSync`) — heartbeats and request polling while the app is
  closed. Never captures. It reuses one HTTP client, polls fast only when something
  is pending, and ends the session on the server if sharing stops.
- `ShareService` (`mediaProjection` / `camera` / `microphone`) — runs only for an
  approved session, with a permanent notification carrying a **Stop sharing**
  action. `MediaProjection.Callback.onStop` tears the session down if the user
  revokes capture from the system UI.

## Permissions

| Permission | Why |
| --- | --- |
| `INTERNET`, `ACCESS_NETWORK_STATE` | API and signalling |
| `POST_NOTIFICATIONS` | request and sharing notifications (Android 13+) |
| `CAMERA`, `RECORD_AUDIO` | requested only when the matching session type is started |
| `FOREGROUND_SERVICE` + `_DATA_SYNC` / `_MEDIA_PROJECTION` / `_CAMERA` / `_MICROPHONE` | required by Android 14 for the two services |

## Testing checklist on a device

1. Parent app: create the account, tap **Pair a child device** and read the code.
2. Child app: type the code, tap **Continue** then **Approve link**. In the Child app
   turn on **Share my screen**, **Share my camera** and **Share my location**.
3. Parent app: the child card shows the map with the real position. Move the phone and
   confirm the marker follows within ~25 s (the Child app sends a fix every 20 s).
4. Parent app: **Request live view** → Screen, 5 min → the child phone gets a
   notification within ~5 s.
5. Child app: **Approve once** → **Start sharing** → accept the system screen-cast dialog.
6. Parent app: **Watch live** → video appears; status shows *Live*. Stop on either side
   and confirm both ends close and the server audit shows `media.channel_opened` /
   `media.channel_closed`.
7. Repeat for front and back camera, then microphone (expect audio only).
8. Request **Back camera with sound** and **Screen with sound**: approve on the phone,
   tap Start sharing, and check the parent hears the room. The phone must ask for the
   microphone permission once, and the sharing notification stays visible.
9. Deny a request and confirm the Parent app shows `DENIED` and cannot watch.
10. Revoke the device from the web console while sharing: the child app's next poll
    drops the link and the session ends.

## Known gaps

- Location is implemented on both sides: **Share my location** in the Child app asks
  for the Android location permission, and `MonitoringService` (type
  `dataSync|location`) sends the newest fix from `LocationManager` about every 20 s
  while the switch is on. The Parent app draws those real points on an OpenStreetMap
  map. Usage events, notifications and screen-time policies are still server-side only
  (`/v1/device/usage/events`, `/v1/device/notifications`).
- The Parent app map needs internet access to `tile.openstreetmap.org`. Without it the
  marker and accuracy circle still draw, but the tiles stay blank.
- The Parent app requests live views one at a time and keeps the map inside each child
  card; there is no full-screen map yet.
- No recording, by design: media is live and discarded.
- Doze can delay request polling on the device; the parent side is push-driven over
  `/v1/ws`, so approvals and endings are immediate. `ShareService` is unaffected
  while running.
- The device has no push socket (that endpoint is user-token only), so a new request
  reaches the phone within the poll interval, not instantly.
- Standing access removes the app-level approval, not the platform's: Android shows its
  MediaProjection dialog for every screen capture session, by design and with no
  legitimate bypass. Camera and microphone need their runtime permission once.
- Only verified on one physical phone (Galaxy M14, Android 15): both APKs install and
  launch, and the phone reaches the server over the LAN. A full two-phone session has
  not been run.
- Peer-to-peer needs a reachable path. On symmetric NAT or a corporate network,
  configure TURN on the server (`GUARDIANX_TURN_URL`, `GUARDIANX_TURN_SECRET`).
