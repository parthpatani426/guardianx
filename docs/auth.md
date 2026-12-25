# Signing in

GuardianX has one account system. Every method below ends in the same GuardianX bearer
token, the same families and the same audit trail — Google and email codes are ways to
prove you own an address, not a second identity provider.

| Method | What the user does | Needs |
| --- | --- | --- |
| Email + password | types an address and password, enters the emailed 6-digit code | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` |
| Google | presses **Continue with Google** | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Emailed code | types their address, receives 6 digits, pastes them | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` |
| Password reset | types their address, receives 6 digits, sets a new password | `GUARDIANX_SMTP_*` or `RESEND_API_KEY` |

A method whose configuration is missing is **hidden** in the UI (and answers `503` with
an explanation if called directly). Nothing silently pretends to work.

## Pages

Each screen is a real URL served by the API (`backend/app/main.py`), rendered by the SPA
in `web/app.js`:

| URL | Screen |
| --- | --- |
| `/login` | sign in (Google, password, email code) |
| `/register` | create an account (Google, password, email code) |
| `/dashboard` | home: family overview, map, devices |
| `/usage` | screen time, app detail, trends |
| `/alerts` | place alerts, live sessions, audit |
| `/profile` | account, devices, pairing, data controls |
| `/child` | Child site: this browser acting as the monitored device (`/companion` is an alias) |

`/` sends a signed-in visitor to `/dashboard` and everyone else to `/login`.

## Creating an account

On `/register` the password form takes the name, a unique email address, the password,
the family name and the consent confirmation. The account is created only after the
email address is proven:

1. `POST /v1/auth/register/code` with `{"email": "..."}`. The address must be valid and
   not used by another account (`409` "That email already has an account"). A 6-digit
   code is emailed with the same rules as the other codes: 10 minutes, 5 tries,
   30-second resend cooldown, one live code per address and purpose.
2. `POST /v1/auth/register/confirm` with `email`, `code`, `password`, `display_name` and
   `family_name`. A wrong or expired code creates nothing (`401` / `410`). On success it
   returns the same session payload as a login, with `email_verified: true`, one new
   family, and audit events `auth.register` (provider `email_verified`).

The code is stored with `purpose = "register"`, so a sign-in code cannot confirm a
registration and a register code cannot reset a password.

`POST /v1/auth/register` stays available for existing API clients. It creates the
account directly from `email` + `password` (still unique per address); the website
does not use it.

With no mail transport configured, step 1 answers `503` and says what to set
(`GUARDIANX_SMTP_*` or `RESEND_API_KEY`). With `GUARDIANX_OTP_DEV_LOG=1` the page shows
the code instead of sending it.

## Google Sign-In

GuardianX runs the OAuth 2.0 authorization-code flow **server-side with PKCE**; the
browser never sees the client secret and no Google token is stored.

1. Open <https://console.cloud.google.com/apis/credentials> and create an
   **OAuth client ID → Web application**.
2. Add the authorised redirect URI for each origin you use, exactly:
   * `http://localhost:8000/v1/auth/google/callback` for local work,
   * `https://your-domain.example/v1/auth/google/callback` in production.
3. Copy the client id and secret into `.env`:

```bash
GOOGLE_CLIENT_ID=000000000000-xxxxxxxxxxxxxxxx.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=...
# Behind Caddy/proxy, pin the public origin so the redirect matches exactly:
GUARDIANX_PUBLIC_ORIGIN=https://your-domain.example
```

4. Restart the API. `GET /v1/meta` then reports `"google_login": {"enabled": true}` and
   the button appears.

Google does not accept a bare LAN address (`http://192.168.x.x:8000`) as a redirect URI.
Use `localhost` on the same machine, or an HTTPS domain.

Behaviour:

* an email Google has verified links to the existing account with that address, so a
  password user can add Google without a second account;
* a new verified email creates the account **and** a family, recorded as
  `auth.register` with `provider: "google"`;
* an account created only with Google cannot be entered with a password;
* the callback returns a single-use code in the URL fragment
  (`/login#google=…`), which the SPA trades for a token via `POST /v1/auth/google/exchange`.
  Fragments are not sent to servers or referrers; codes expire in two minutes.

## Emailed one-time codes

Sign-in without a password: the address gets a 6-digit code, and the code is the login.

### SMTP (any provider, including a Gmail app password)

```bash
GUARDIANX_SMTP_HOST=smtp.gmail.com
GUARDIANX_SMTP_PORT=587
GUARDIANX_SMTP_USER=you@gmail.com
GUARDIANX_SMTP_PASSWORD=app-password-from-google-account
GUARDIANX_MAIL_FROM=GuardianX <you@gmail.com>
```

Gmail requires an **App Password** (2-Step Verification on) — your normal password is
rejected by Google, not by GuardianX. Port `465` uses implicit TLS; `587` uses STARTTLS
(`GUARDIANX_SMTP_TLS=0` disables it for a local sink or a trusted relay).

### Resend (HTTP API, no SMTP)

```bash
RESEND_API_KEY=re_...
GUARDIANX_MAIL_FROM=GuardianX <no-reply@your-verified-domain>
```

### Local development without a mail provider

```bash
GUARDIANX_OTP_DEV_LOG=1
```

No code is emailed. The server prints the code to its log **and** returns it as
`dev_code` in the `/v1/auth/otp/request` answer, so the sign-in page can show it under the
code field. Remove the flag and both stop: the response carries no code and a real mail
provider is required. Never enable it on a server that other people use.

### Rules enforced by the server

| Rule | Value |
| --- | --- |
| Code length | 6 digits, generated with a CSPRNG |
| Storage | HMAC-SHA256 keyed with `GUARDIANX_SECRET` — the code itself is not stored |
| Lifetime | 10 minutes |
| Wrong tries | 5, then the code is burned |
| Resend cooldown | 30 seconds per address (`429` with the wait) |
| Live codes | one per address and purpose; a new one retires the previous |
| Per-IP limits | 12 requests / 15 min, 30 verifications / 15 min |

Audit events: `auth.register` (provider `email_otp`) and `auth.login` (provider
`email_otp`).

## Password reset

**Forgot your password?** on `/login` (or `POST /v1/auth/password/reset`, then
`POST /v1/auth/password/reset/confirm`) emails a 6-digit code that lets the owner set a
new password. A successful reset signs the person in with the new password.

* A reset code is stored with `purpose = "reset"`. A sign-in code cannot reset a password
  and a reset code cannot sign anyone in: the lookup filters on the purpose.
* An address with no account gets the same `{"sent": true}` answer and **no email**, so the
  endpoint cannot be used to find out who has an account.
* The same lifetime, wrong-try limit and resend cooldown apply, with 8 reset requests per
  15 minutes per IP.
* A successful reset writes `auth.password_reset` to the family audit trail.
* **Forgot your password?** is shown on the login page. With no mail transport
  configured the request answers `503` with the setup hint, and no code is created.

## Changing your sign-in details

**Profile → Sign-in details** on the console (or `PATCH /v1/auth/me` with
`current_password`, `display_name` and/or `email`) changes the name and the sign-in
address. The current password is always required, so a stolen session token cannot lock
the owner out.

* The new address must be valid and unused by another account (`422` / `409`).
* A changed address starts unverified: `email_verified_at` is cleared, and the profile
  says so. Sign in once with an email code to prove the address.
* The change writes `auth.profile_updated` to the family audit trail, with the field
  names that changed.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| No Google button | `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` not both set, or the API was not restarted |
| `redirect_uri_mismatch` from Google | the URI in Google Cloud Console differs from `/v1/auth/google/callback` on the origin you opened (scheme, port, host, trailing slash) |
| No "Email code" tab | no SMTP/Resend configuration and `GUARDIANX_OTP_DEV_LOG` is off |
| Code not shown on the page | `GUARDIANX_OTP_DEV_LOG` is off (expected with SMTP/Resend); read the code from the email |
| `535 Authentication failed` | SMTP credentials wrong, or Gmail without an App Password |
| `502` on requesting a code | the mail provider rejected the message; the server log has the provider's response |
| Code "not right" five times | request a new code; the old one is burned |

## Known gaps

* No refresh-token rotation: tokens are bearer tokens with `GUARDIANX_TOKEN_TTL_MINUTES`.
* Password hashing is PBKDF2-SHA256 (260k iterations), not Argon2id.
