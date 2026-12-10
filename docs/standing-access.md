# Standing access — approve once, not every time

GuardianX originally asked the person holding the phone to approve **every** screen or
camera session. That is the right default for a first request and the wrong experience
for repeated help ("show me the router light again"). The phone can now approve a
capability **once**, and requests covered by that approval start without asking again.

This is a deliberate, bounded consent model, not a hidden backdoor. It is implemented in
the backend, the Kotlin Companion, and the parent console, and it is covered by
`backend/tests/media_grants.py` (34 checks).

## Model

A `media_grants` row is one capability (`screen`, `camera`, `microphone`) approved by the
**device**:

| Field | Meaning |
| --- | --- |
| `status` | `active`, `revoked`, `expired` |
| `expires_at` | `NULL` means "until I switch it off"; otherwise a UTC deadline (≤ 168 h) |
| `max_session_seconds` | Cap for **each** session, so standing access can never become an open stream |
| `granted_at`, `last_used_at`, `revoked_at`, `revoked_reason` | Accountability |

Four invariants make it safe:

1. **Only the device can grant it.** `POST /v1/device/media-grants` requires a device
   credential. A user token gets `401` — a parent cannot grant access to someone else's
   phone.
2. **The consent switch stays authoritative.** Creating a grant requires that category's
   consent to be on; turning the switch off makes the grant inert immediately (`active:
   false`, requests fall back to asking) without deleting the audit trail.
3. **Every session stays bounded.** `max_duration_s` is `min(requested, grant cap)`, and
   the existing expiry worker still ends overruns.
4. **Both sides can revoke, and revocation is not cosmetic.** A guardian
   (`DELETE /v1/devices/{id}/media-grants/{capability}`) or the phone
   (`DELETE /v1/device/media-grants/{capability}`) ends any live session that used it,
   closes the WebRTC channel, and writes `media.grant.revoked`.

## Request flow with standing access

```
parent console ──POST /v1/media-sessions──────────────▶ backend
                                                        │ active grant + consent on?
                                                        │ yes → session ACTIVE (auto_approved)
                                                        │ no  → WAITING_FOR_DEVICE (ask the phone)
                                                        ▼
companion poll  ◀── GET /v1/device/session-requests ───┘
     │ ACTIVE + auto_approved
     ├─ camera / microphone → ShareService starts immediately (visible FGS + notification)
     └─ screen              → notification "access already approved — tap to start"
```

## What Android still requires (and why we do not fake it)

| Capability | App-level re-approval | Android system prompt |
| --- | --- | --- |
| Camera | removed by the grant | runtime `CAMERA` permission, granted once |
| Microphone | removed by the grant | runtime `RECORD_AUDIO`, granted once |
| Screen | removed by the grant | **MediaProjection consent dialog, every capture session** |

`MediaProjectionManager.createScreenCaptureIntent()` must be launched from an Activity and
its result token is valid for one capture. Android enforces this so no app can silently
mirror a screen. GuardianX therefore removes the *application* prompt and keeps the system
one: the phone shows a high-priority notification, the user taps it, taps **Start
sharing**, and Android's own dialog is the final confirmation. Claiming otherwise would be
a false statement about what the app does.

## UI

* **Companion → "Remember my approval"**: one switch per capability with the exact state
  ("On until you switch it off", "On until 2026-11-28 18:20", "Off — every request asks
  you first"). Switching a capability's sharing off disables its switch with a hint.
* **Companion → pending request**: besides **Approve once** and **Decline**, there is
  **Approve · don't ask again for an hour**, which activates the session *and* creates a
  one-hour grant (`remember_hours` on the decision call).
* **Parent console → device details**: a row per capability showing standing access and a
  **Revoke** button; the request dialog states whether the request will start immediately.

## API

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/v1/device/media-grants` | device | what this phone has pre-approved |
| `POST` | `/v1/device/media-grants` | device | create/replace a grant (`capability`, `hours`, `max_session_seconds`) |
| `DELETE` | `/v1/device/media-grants/{capability}` | device | switch it off, ending any live session |
| `GET` | `/v1/devices/{id}/media-grants` | parent | visibility for the family |
| `DELETE` | `/v1/devices/{id}/media-grants/{capability}` | parent | guardian revocation |
| `POST` | `/v1/media-sessions/{id}/decision` | device | `remember_hours` = approve-and-remember |

`/v1/meta` advertises the feature under `media.standing_access`, including
`requires_android_system_consent: ["screen"]`, so a client can explain the limitation
before the user relies on it.

## Audit events

`media.grant.created` (with `capability`, `hours`, `max_session_seconds`),
`media.grant.revoked` (with `by: "device" | "guardian"`), `session.auto_approved` (with
`grant_id`). No media, frames or content is stored at any point.
