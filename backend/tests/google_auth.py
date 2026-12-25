"""Google Sign-In end-to-end test without real Google credentials.

Starts a stub identity provider on loopback and a GuardianX instance pointed at it, so
the whole flow — state, PKCE, code exchange, account creation/linking, one-time
redemption, replay rejection — is exercised for real over HTTP.

    python tests/google_auth.py

Nothing is mocked inside the application: only Google's three endpoints are local.
"""
from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable

FAILURES: list[str] = []
CHECKS = 0
TOKEN_REQUESTS: list[dict] = []
STUB_PROFILE: dict = {
    "sub": "stub-google-subject",
    "email": "",
    "email_verified": True,
    "name": "Google Person",
    "picture": "",
}


def check(condition: bool, label: str) -> None:
    global CHECKS
    CHECKS += 1
    if condition:
        print(f"  ok    {label}")
    else:
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def call(method: str, url: str, body=None, token: str | None = None):
    """Returns (status, json-or-text, headers) and never follows a redirect."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with OPENER.open(request, timeout=20) as response:
            raw = response.read()
            return response.status, _decode(raw), dict(response.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, _decode(raw), dict(exc.headers or {})


def _decode(raw: bytes):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.decode(errors="replace")


class StubIdP(http.server.BaseHTTPRequestHandler):
    """The three Google endpoints the flow touches, nothing more."""

    def log_message(self, *_args):  # silence the default stderr spam
        return

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/authorize":
            if query.get("client_id", [""])[0] != "test-client-id":
                self._send(400, {"error": "wrong client"})
                return
            redirect = query.get("redirect_uri", [""])[0]
            state = query.get("state", [""])[0]
            location = f"{redirect}?{urllib.parse.urlencode({'code': 'stub-auth-code', 'state': state})}"
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()
            return
        if parsed.path == "/userinfo":
            if self.headers.get("Authorization") != "Bearer stub-access-token":
                self._send(401, {"error": "no token"})
                return
            self._send(200, STUB_PROFILE)
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        if self.path == "/token":
            TOKEN_REQUESTS.append({key: values[0] for key, values in form.items()})
            if form.get("code", [""])[0] != "stub-auth-code":
                self._send(400, {"error": "invalid_grant"})
                return
            if form.get("client_secret", [""])[0] != "test-client-secret":
                self._send(401, {"error": "invalid_client"})
                return
            self._send(200, {"access_token": "stub-access-token", "token_type": "Bearer", "expires_in": 3600})
            return
        self._send(404, {"error": "not found"})

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_idp(port: int) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), StubIdP)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start_app(port: int, db_path: Path, env_extra: dict) -> subprocess.Popen:
    env = {
        **os.environ,
        # Keep the test on its own SQLite file even when backend/.env names Supabase.
        "GUARDIANX_DATABASE_URL": "",
        "GUARDIANX_DB_PATH": str(db_path),
        "GUARDIANX_SECRET": "test-secret-for-google-flow",
        **env_extra,
    }
    process = subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            status, _body, _headers = call("GET", f"{base}/health")
            if status == 200:
                return process
        except Exception:  # noqa: BLE001 - server not up yet
            pass
        time.sleep(0.25)
    process.terminate()
    raise SystemExit(f"GuardianX test server on {port} did not start")


def google_flow(base: str, mode: str = "login") -> tuple[str, str]:
    """Run start → stub authorize → callback and return the redirect Location."""
    status, _body, headers = call("GET", f"{base}/v1/auth/google/start?mode={mode}")
    authorize_url = headers.get("Location") or headers.get("location") or ""
    status, _body, headers = call("GET", authorize_url)
    callback_url = headers.get("Location") or headers.get("location") or ""
    status, _body, headers = call("GET", callback_url)
    return callback_url, (headers.get("Location") or headers.get("location") or "")


def main() -> int:
    print("GuardianX Google Sign-In test (local stub identity provider)")

    idp_port, app_port, plain_port = free_port(), free_port(), free_port()
    email = f"google-{uuid.uuid4().hex[:8]}@example.com"
    STUB_PROFILE["email"] = email
    STUB_PROFILE["sub"] = f"google-sub-{uuid.uuid4().hex[:10]}"

    idp = start_idp(idp_port)
    idp_base = f"http://127.0.0.1:{idp_port}"
    db_path = Path(os.getenv("TEMP", "/tmp")) / f"gx-google-{uuid.uuid4().hex[:8]}.db"
    app = start_app(
        app_port,
        db_path,
        {
            "GOOGLE_CLIENT_ID": "test-client-id",
            "GOOGLE_CLIENT_SECRET": "test-client-secret",
            "GOOGLE_AUTH_URL": f"{idp_base}/authorize",
            "GOOGLE_TOKEN_URL": f"{idp_base}/token",
            "GOOGLE_USERINFO_URL": f"{idp_base}/userinfo",
            "GUARDIANX_PUBLIC_ORIGIN": f"http://127.0.0.1:{app_port}",
        },
    )
    base = f"http://127.0.0.1:{app_port}"
    plain_app = None
    try:
        status, meta, _ = call("GET", f"{base}/v1/meta")
        check(status == 200 and meta.get("google_login", {}).get("enabled") is True,
              "meta advertises Google sign-in when it is configured")

        status, page, _ = call("GET", f"{base}/login")
        check(status == 200 and "GuardianX" in str(page), "GET /login serves the sign-in page")
        status, page, _ = call("GET", f"{base}/register")
        check(status == 200 and "GuardianX" in str(page), "GET /register serves the registration page")

        # ---- start redirects to Google with state + PKCE
        status, _body, headers = call("GET", f"{base}/v1/auth/google/start?mode=register")
        location = headers.get("Location") or headers.get("location") or ""
        parsed = urllib.parse.urlparse(location)
        query = urllib.parse.parse_qs(parsed.query)
        check(status == 302 and location.startswith(f"{idp_base}/authorize"),
              "start redirects the browser to Google")
        check(query.get("client_id", [""])[0] == "test-client-id", "the client id is sent")
        check(query.get("response_type", [""])[0] == "code", "authorization code flow is requested")
        check("email" in (query.get("scope", [""])[0] or ""), "the email scope is requested")
        check(len(query.get("state", [""])[0] or "") >= 32, "a 256-bit state is generated")
        check(query.get("code_challenge_method", [""])[0] == "S256", "PKCE S256 challenge is sent")
        check(query.get("redirect_uri", [""])[0] == f"http://127.0.0.1:{app_port}/v1/auth/google/callback",
              "the redirect URI matches the registered callback")
        check("client_secret" not in location, "the client secret never reaches the browser")

        # ---- state is single use
        callback_url, login_location = google_flow(base, "register")
        check(login_location.startswith("/login#google="),
              "callback hands the SPA a one-time code, not a token")
        exchange_code = login_location.split("#google=", 1)[1]
        check(len(exchange_code) >= 20, "the one-time code is high entropy")

        status, _body, _headers = call("GET", callback_url)
        check(status in (409, 400), "replaying the callback state is rejected")

        status, result, _ = call("POST", f"{base}/v1/auth/google/exchange", {"code": exchange_code})
        check(status == 200 and bool(result.get("token")), "the one-time code becomes a session")
        user = result.get("user") or {}
        check(user.get("email") == email, "the Google email becomes the account email")
        check(user.get("auth_provider") == "google", "the account records that it uses Google")
        check(user.get("google_linked") is True, "the Google subject is linked")
        check(len(result.get("families") or []) == 1, "a family is created for a new Google account")
        token = result["token"]
        user_id = user.get("id")

        status, me, _ = call("GET", f"{base}/v1/auth/me", token=token)
        check(status == 200 and me["user"]["email"] == email, "the issued token authenticates")

        status, _body, _ = call("POST", f"{base}/v1/auth/google/exchange", {"code": exchange_code})
        check(status == 409, "the one-time code cannot be redeemed twice")

        status, _body, _ = call("POST", f"{base}/v1/auth/google/exchange", {"code": "x" * 40})
        check(status == 400, "an unknown one-time code is rejected")

        status, _body, _ = call(
            "GET", f"{base}/v1/auth/google/callback?code=stub-auth-code&state=not-a-real-state"
        )
        check(status == 400, "a forged state is rejected")

        check(bool(TOKEN_REQUESTS), "the code was exchanged server-side at Google's token endpoint")
        if TOKEN_REQUESTS:
            sent = TOKEN_REQUESTS[-1]
            check(sent.get("grant_type") == "authorization_code", "grant_type is authorization_code")
            check(len(sent.get("code_verifier", "")) >= 43, "the PKCE verifier is sent to Google")
            check(sent.get("code") == "stub-auth-code", "the authorization code is forwarded")
            check(sent.get("redirect_uri", "").endswith("/v1/auth/google/callback"),
                  "the same redirect URI is used for the token exchange")

        # ---- a second sign-in reuses the same account, no duplicate family
        _callback, second_location = google_flow(base, "login")
        second_code = second_location.split("#google=", 1)[1]
        status, second, _ = call("POST", f"{base}/v1/auth/google/exchange", {"code": second_code})
        check(status == 200 and second["user"]["id"] == user_id, "signing in again reuses the account")
        check(len(second.get("families") or []) == 1, "no second family is created")

        # ---- Google-only accounts cannot be entered with a password
        status, _body, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": email, "password": "guess-guess-1"}
        )
        check(status == 401, "a Google-only account rejects password sign-in")

        # ---- an existing password account can add Google with the same verified email
        link_email = f"link-{uuid.uuid4().hex[:8]}@example.com"
        status, registered, _ = call(
            "POST",
            f"{base}/v1/auth/register",
            {
                "email": link_email,
                "password": "password-123",
                "display_name": "Link Me",
                "family_name": "Link Family",
            },
        )
        check(status == 201, "a password account exists to link")
        STUB_PROFILE["email"] = link_email
        STUB_PROFILE["sub"] = f"google-sub-{uuid.uuid4().hex[:10]}"
        _callback, link_location = google_flow(base, "login")
        status, linked, _ = call(
            "POST", f"{base}/v1/auth/google/exchange", {"code": link_location.split("#google=", 1)[1]}
        )
        check(status == 200 and linked["user"]["id"] == registered["user"]["id"],
              "Google links to the existing account with the same verified email")
        check(linked["user"]["auth_provider"] == "password+google", "the account records both methods")
        status, _body, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": link_email, "password": "password-123"}
        )
        check(status == 200, "the password still works after linking Google")

        # ---- a server without credentials hides the feature instead of failing late
        plain_db = Path(os.getenv("TEMP", "/tmp")) / f"gx-google-plain-{uuid.uuid4().hex[:8]}.db"
        plain_app = start_app(plain_port, plain_db, {})
        plain = f"http://127.0.0.1:{plain_port}"
        status, meta, _ = call("GET", f"{plain}/v1/meta")
        check(status == 200 and meta.get("google_login", {}).get("enabled") is False,
              "an unconfigured server reports Google sign-in as disabled")
        status, _body, _ = call("GET", f"{plain}/v1/auth/google/start")
        check(status == 503, "an unconfigured server answers 503 with a clear message")
    finally:
        for process in (app, plain_app):
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        idp.shutdown()
        for path in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
            path.unlink(missing_ok=True)
        if plain_app is not None:
            for suffix in ("", "-wal", "-shm"):
                Path(f"{plain_db}{suffix}").unlink(missing_ok=True)

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("Failed:")
        for label in FAILURES:
            print(f"  - {label}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
