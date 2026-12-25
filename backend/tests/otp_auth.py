"""Email one-time-code sign-in, tested against a real SMTP conversation.

A tiny SMTP sink on loopback captures the message, so the test proves the code was
actually composed and sent — not just that an endpoint answered 200.

    python tests/otp_auth.py
"""
from __future__ import annotations

import json
import os
import re
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable

FAILURES: list[str] = []
CHECKS = 0
MESSAGES: list[dict] = []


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


def call(method: str, url: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return response.status, _decode(raw), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read()), dict(exc.headers or {})


def _decode(raw: bytes):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.decode(errors="replace")


class SmtpSink(socketserver.StreamRequestHandler):
    """Just enough SMTP for smtplib: HELO/EHLO, MAIL, RCPT, DATA, QUIT."""

    def handle(self) -> None:  # noqa: C901 - a protocol loop is clearer flat
        self._send("220 sink.local ESMTP test")
        sender, recipients = "", []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode(errors="replace").strip()
            verb = text.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self._send("250-sink.local")
                self._send("250-8BITMIME")
                self._send("250 SIZE 10485760")
            elif verb == "MAIL":
                sender = text
                self._send("250 OK")
            elif verb == "RCPT":
                recipients.append(text)
                self._send("250 OK")
            elif verb == "DATA":
                self._send("354 End data with <CR><LF>.<CR><LF>")
                chunks = []
                while True:
                    data = self.rfile.readline()
                    if not data or data.strip() == b".":
                        break
                    chunks.append(data)
                MESSAGES.append(
                    {
                        "from": sender,
                        "to": recipients[:],
                        "body": b"".join(chunks).decode(errors="replace"),
                    }
                )
                self._send("250 OK queued")
            elif verb == "RSET":
                sender, recipients = "", []
                self._send("250 OK")
            elif verb == "NOOP":
                self._send("250 OK")
            elif verb == "QUIT":
                self._send("221 Bye")
                return
            else:
                self._send("502 Command not implemented")

    def _send(self, line: str) -> None:
        self.wfile.write(f"{line}\r\n".encode())
        self.wfile.flush()


def start_app(port: int, db_path: Path, env_extra: dict) -> subprocess.Popen:
    env = {
        **os.environ,
        # Keep the test on its own SQLite file even when backend/.env names Supabase.
        "GUARDIANX_DATABASE_URL": "",
        "GUARDIANX_DB_PATH": str(db_path),
        "GUARDIANX_SECRET": "test-secret-for-otp-flow",
        # The developer's backend/.env is loaded by the app too, so pin the escape hatch
        # off here; the dev-log case below switches it on explicitly.
        "GUARDIANX_OTP_DEV_LOG": "0",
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
            if call("GET", f"{base}/health")[0] == 200:
                return process
        except Exception:  # noqa: BLE001 - server not up yet
            pass
        time.sleep(0.25)
    process.terminate()
    raise SystemExit(f"GuardianX test server on {port} did not start")


def code_from(message: dict) -> str:
    """Pick the 6-digit token that appears most often (text + html template)."""
    found = re.findall(r"(?<!\d)(\d{6})(?!\d)", message["body"])
    if not found:
        return ""
    return Counter(found).most_common(1)[0][0]


def main() -> int:
    print("GuardianX email one-time-code test (local SMTP sink)")

    smtp_port, app_port, plain_port, dev_port = free_port(), free_port(), free_port(), free_port()
    sink = socketserver.ThreadingTCPServer(("127.0.0.1", smtp_port), SmtpSink)
    sink.daemon_threads = True
    threading.Thread(target=sink.serve_forever, daemon=True).start()

    email = f"otp-{uuid.uuid4().hex[:8]}@example.com"
    db_path = Path(os.getenv("TEMP", "/tmp")) / f"gx-otp-{uuid.uuid4().hex[:8]}.db"
    app = start_app(
        app_port,
        db_path,
        {
            "GUARDIANX_SMTP_HOST": "127.0.0.1",
            "GUARDIANX_SMTP_PORT": str(smtp_port),
            "GUARDIANX_SMTP_TLS": "0",
            "GUARDIANX_MAIL_FROM": "guardianx@test.local",
        },
    )
    base = f"http://127.0.0.1:{app_port}"
    plain_app = dev_app = None
    plain_db = dev_db = Path(os.getenv("TEMP", "/tmp")) / f"gx-otp-unused-{uuid.uuid4().hex[:8]}.db"
    try:
        status, meta, _ = call("GET", f"{base}/v1/meta")
        check(status == 200 and meta.get("email_otp", {}).get("enabled") is True,
              "meta advertises email sign-in when SMTP is configured")

        status, sent, _ = call("POST", f"{base}/v1/auth/otp/request", {"email": email})
        check(status == 200 and sent.get("sent") is True, "a code is accepted for sending")
        check("code" not in sent, "the API never echoes the code back")
        check(sent.get("expires_in", 0) >= 300, "the code lifetime is reported")
        check(bool(MESSAGES), "the SMTP transport actually received a message")
        message = MESSAGES[-1] if MESSAGES else {"body": "", "to": [], "from": ""}
        check(any(email in line for line in message["to"]), "the email is addressed to the account")
        code = code_from(message)
        check(bool(re.fullmatch(r"\d{6}", code or "")), "the email contains a 6-digit code")
        check("GuardianX" in message["body"], "the email identifies GuardianX")
        check(str(code) not in json.dumps(sent), "the code is not present in the API response")

        status, again, _ = call("POST", f"{base}/v1/auth/otp/request", {"email": email})
        check(status == 429 and "seconds" in str(again.get("detail", "")).lower(),
              "a second request inside the cooldown is refused")

        wrong = "000000" if code != "000000" else "111111"
        status, bad, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": wrong}
        )
        check(status == 401 and "not right" in str(bad.get("detail", "")),
              "a wrong code is rejected")
        check("tries" in str(bad.get("detail", "")), "the remaining attempts are reported")

        status, verified, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": code}
        )
        check(status == 200 and bool(verified.get("token")), "the emailed code signs in")
        user = verified.get("user") or {}
        check(user.get("email") == email, "the account uses the address that received the code")
        check(user.get("email_verified") is True, "the address is marked verified")
        check(len(verified.get("families") or []) == 1, "a new address gets its own family")
        token, user_id = verified.get("token", ""), user.get("id")

        status, me, _ = call("GET", f"{base}/v1/auth/me", token=token)
        check(status == 200 and me["user"]["email"] == email, "the session token works")

        status, _body, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": code}
        )
        check(status == 400, "a used code cannot be redeemed again")

        status, _body, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": "1234567"}
        )
        check(status == 422, "a malformed code is a validation error")

        status, _body, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": "123456"}
        )
        check(status in (400, 401, 410), "an unknown code is refused")

        # A returning user: clear the cooldown directly in the test database, then sign in.
        with sqlite3.connect(db_path) as con:
            con.execute("update email_otps set created_at = datetime(created_at, '-2 minutes')")
            con.commit()
        status, _sent2, _ = call("POST", f"{base}/v1/auth/otp/request", {"email": email})
        check(status == 200, "a new code can be requested after the cooldown")
        second_code = code_from(MESSAGES[-1]) if MESSAGES else ""
        status, second, _ = call(
            "POST", f"{base}/v1/auth/otp/verify", {"email": email, "code": second_code}
        )
        check(status == 200 and second["user"]["id"] == user_id,
              "signing in again reuses the same account")
        check(len(second.get("families") or []) == 1, "no duplicate family is created")

        # Sign-up with a password: the address must first get a verification code.
        reg_email = f"register-{uuid.uuid4().hex[:8]}@example.com"
        status, _taken, _ = call("POST", f"{base}/v1/auth/register/code", {"email": email})
        check(status == 409, "a taken email cannot start a registration")
        status, reg_sent, _ = call("POST", f"{base}/v1/auth/register/code", {"email": reg_email})
        check(status == 200 and reg_sent.get("email") == reg_email,
              "a new email gets a verification code")
        check("code" not in reg_sent, "the register API never echoes the code back")
        reg_code = code_from(MESSAGES[-1]) if MESSAGES else ""
        check(re.fullmatch(r"\d{6}", reg_code or "") is not None,
              "the verification email has a 6-digit code")
        status, _no_user, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": reg_email, "password": "register-pass-1"}
        )
        check(status == 401, "no account exists before the code is verified")
        wrong_reg = "000000" if reg_code != "000000" else "111111"
        status, _bad_reg, _ = call(
            "POST", f"{base}/v1/auth/register/confirm",
            {"email": reg_email, "code": wrong_reg, "password": "register-pass-1"},
        )
        check(status == 401, "a wrong verification code cannot create the account")
        status, reg_in, _ = call(
            "POST", f"{base}/v1/auth/register/confirm",
            {
                "email": reg_email,
                "code": reg_code,
                "password": "register-pass-1",
                "display_name": "New Parent",
                "family_name": "Test family",
            },
        )
        check(status == 201 and bool(reg_in.get("token")), "the emailed code creates the account")
        check((reg_in.get("user") or {}).get("email") == reg_email,
              "the account uses the verified email")
        check((reg_in.get("user") or {}).get("email_verified") is True,
              "the new address is marked verified")
        check(len(reg_in.get("families") or []) == 1, "the new account gets one family")
        status, _replay, _ = call(
            "POST", f"{base}/v1/auth/register/confirm",
            {"email": reg_email, "code": reg_code, "password": "register-pass-2"},
        )
        check(status == 400, "a used verification code cannot be replayed")
        status, reg_login, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": reg_email, "password": "register-pass-1"}
        )
        check(status == 200 and bool(reg_login.get("token")),
              "the new account signs in with its password")

        # Forgot password: a reset code goes to the registered email and sets a new password.
        status, reset_sent, _ = call("POST", f"{base}/v1/auth/password/reset", {"email": reg_email})
        check(status == 200 and reset_sent.get("email") == reg_email,
              "a reset code is sent to the registered email")
        reset_code = code_from(MESSAGES[-1]) if MESSAGES else ""
        check(re.fullmatch(r"\d{6}", reset_code or "") is not None,
              "the reset email has a 6-digit code")
        status, reset_in, _ = call(
            "POST", f"{base}/v1/auth/password/reset/confirm",
            {"email": reg_email, "code": reset_code, "password": "reset-pass-99"},
        )
        check(status == 200 and bool(reset_in.get("token")),
              "the reset code sets a new password")
        status, _old_pw, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": reg_email, "password": "register-pass-1"}
        )
        check(status == 401, "the old password stops working after a reset")
        status, new_login, _ = call(
            "POST", f"{base}/v1/auth/login", {"email": reg_email, "password": "reset-pass-99"}
        )
        check(status == 200 and bool(new_login.get("token")), "the new password signs in")

        # Pages are real URLs, not hash routes.
        for path in ("/", "/login", "/register", "/dashboard", "/usage", "/alerts", "/profile", "/companion"):
            status, page, _ = call("GET", f"{base}{path}")
            check(status == 200 and "GuardianX" in str(page), f"GET {path} serves the app shell")

        plain_db = Path(os.getenv("TEMP", "/tmp")) / f"gx-otp-plain-{uuid.uuid4().hex[:8]}.db"
        plain_app = start_app(plain_port, plain_db, {})
        plain = f"http://127.0.0.1:{plain_port}"
        status, meta, _ = call("GET", f"{plain}/v1/meta")
        check(status == 200 and meta.get("email_otp", {}).get("enabled") is False,
              "without SMTP the server reports email sign-in as disabled")
        status, _body, _ = call("POST", f"{plain}/v1/auth/otp/request", {"email": email})
        check(status == 503, "without SMTP requesting a code explains the missing setup")

        # Local development escape hatch: with no mail provider and GUARDIANX_OTP_DEV_LOG=1
        # the code is shown to the page instead of being emailed. Never on a real server.
        dev_db = Path(os.getenv("TEMP", "/tmp")) / f"gx-otp-dev-{uuid.uuid4().hex[:8]}.db"
        dev_app = start_app(dev_port, dev_db, {"GUARDIANX_OTP_DEV_LOG": "1"})
        dev = f"http://127.0.0.1:{dev_port}"
        status, meta, _ = call("GET", f"{dev}/v1/meta")
        check(status == 200 and meta.get("email_otp", {}).get("enabled") is True,
              "dev-log mode advertises email sign-in without a mail provider")
        status, dev_sent, _ = call("POST", f"{dev}/v1/auth/otp/request", {"email": email})
        check(status == 200 and dev_sent.get("delivery") == "log",
              "dev-log mode reports the log transport")
        check(re.fullmatch(r"\d{6}", str(dev_sent.get("dev_code", ""))) is not None,
              "dev-log mode returns the code so the page can show it")
        status, dev_in, _ = call(
            "POST", f"{dev}/v1/auth/otp/verify", {"email": email, "code": dev_sent.get("dev_code")}
        )
        check(status == 200 and bool(dev_in.get("token")), "the dev-log code signs in")
    finally:
        for process in (app, plain_app, dev_app):
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        sink.shutdown()
        sink.server_close()
        time.sleep(1)  # Windows keeps the SQLite handle for a moment after SIGTERM
        for suffix in ("", "-wal", "-shm"):
            for path in (
                Path(f"{db_path}{suffix}"),
                Path(f"{plain_db}{suffix}"),
                Path(f"{dev_db}{suffix}"),
            ):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("Failed:")
        for label in FAILURES:
            print(f"  - {label}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
