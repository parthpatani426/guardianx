"""Outbound email for sign-in codes.

Two interchangeable transports, chosen by configuration:

* **SMTP** — `GUARDIANX_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_TLS`, `_FROM`.
* **Resend** — `RESEND_API_KEY` + `GUARDIANX_MAIL_FROM` (plain HTTPS, no SDK).

Neither is required to run GuardianX: with nothing configured, `/v1/auth/otp/request`
answers 503 and says exactly what to set. `GUARDIANX_OTP_DEV_LOG=1` is the explicit
local-development escape hatch that prints the code to the server log instead of
sending it, so nobody ever has to guess a code or read it from an API response.
"""
from __future__ import annotations

import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage

from .config import settings

log = logging.getLogger("guardianx.mail")


def configured() -> bool:
    return bool(settings.smtp_host or settings.resend_api_key)


def transport() -> str:
    if settings.smtp_host:
        return "smtp"
    if settings.resend_api_key:
        return "resend"
    if settings.otp_dev_log:
        return "log"
    return ""


def send_login_code(to: str, code: str, minutes: int) -> None:
    """Deliver a sign-in code, or fail loudly so the API can report a real error."""
    subject = f"{code} is your GuardianX sign-in code"
    text = (
        f"Your GuardianX sign-in code is {code}.\n\n"
        f"It works once and expires in {minutes} minutes.\n"
        "If you did not try to sign in, someone typed your address by mistake — "
        "you can ignore this message and your account stays as it was.\n"
    )
    html = (
        "<div style=\"font-family:system-ui,-apple-system,Segoe UI,sans-serif;padding:24px\">"
        "<p style=\"margin:0 0 8px;color:#5b6270\">Your GuardianX sign-in code</p>"
        f"<p style=\"margin:0 0 16px;font-size:30px;font-weight:700;letter-spacing:6px\">{code}</p>"
        f"<p style=\"margin:0;color:#5b6270\">Works once. Expires in {minutes} minutes.</p>"
        "</div>"
    )
    _deliver(to, subject, text, html, code, "sign-in")


def send_register_code(to: str, code: str, minutes: int) -> None:
    """Deliver a code that proves the address before a new account is created."""
    subject = f"{code} is your GuardianX verification code"
    text = (
        f"Your GuardianX verification code is {code}.\n\n"
        f"Enter it to finish creating your account. It works once and expires in {minutes} minutes.\n"
        "If you did not try to create an account, ignore this message — no account was made.\n"
    )
    html = (
        "<div style=\"font-family:system-ui,-apple-system,Segoe UI,sans-serif;padding:24px\">"
        "<p style=\"margin:0 0 8px;color:#5b6270\">Verify your email to finish your GuardianX account</p>"
        f"<p style=\"margin:0 0 16px;font-size:30px;font-weight:700;letter-spacing:6px\">{code}</p>"
        f"<p style=\"margin:0;color:#5b6270\">Works once. Expires in {minutes} minutes. "
        "If you did not try to create an account, no account was made.</p>"
        "</div>"
    )
    _deliver(to, subject, text, html, code, "verification")


def send_reset_code(to: str, code: str, minutes: int) -> None:
    """Deliver a password-reset code. Only sent to an address that has an account."""
    subject = f"{code} is your GuardianX password reset code"
    text = (
        f"Your GuardianX password reset code is {code}.\n\n"
        f"It works once and expires in {minutes} minutes.\n"
        "If you did not ask to reset your password, ignore this message — nothing has "
        "changed and your current password still works.\n"
    )
    html = (
        "<div style=\"font-family:system-ui,-apple-system,Segoe UI,sans-serif;padding:24px\">"
        "<p style=\"margin:0 0 8px;color:#5b6270\">Reset your GuardianX password</p>"
        f"<p style=\"margin:0 0 16px;font-size:30px;font-weight:700;letter-spacing:6px\">{code}</p>"
        f"<p style=\"margin:0;color:#5b6270\">Works once. Expires in {minutes} minutes. "
        "If you did not ask for this, your password still works and nothing has changed.</p>"
        "</div>"
    )
    _deliver(to, subject, text, html, code, "password reset")


def _deliver(to: str, subject: str, text: str, html: str, code: str, label: str) -> None:
    """Send through the configured transport, or raise: the caller reports the failure."""
    mode = transport()
    if mode == "log":
        log.warning("GUARDIANX_OTP_DEV_LOG is on: %s code for %s is %s", label, to, code)
        return
    if mode == "smtp":
        _send_smtp(to, subject, text, html)
        return
    if mode == "resend":
        _send_resend(to, subject, text, html)
        return
    raise RuntimeError("no email transport is configured")


def _sender() -> str:
    return settings.mail_from or settings.smtp_user or "no-reply@guardianx.local"


def _send_smtp(to: str, subject: str, text: str, html: str) -> None:
    message = EmailMessage()
    message["From"] = _sender()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    message.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, context=context, timeout=20
        ) as server:
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
        return
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
        if settings.smtp_tls:
            server.starttls(context=context)
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(message)


def _send_resend(to: str, subject: str, text: str, html: str) -> None:
    payload = json.dumps(
        {"from": _sender(), "to": [to], "subject": subject, "text": text, "html": html}
    ).encode()
    request = urllib.request.Request(
        settings.resend_api_url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        log.error("Resend rejected the message (%s): %s", exc.code, detail)
        raise
    except (urllib.error.URLError, TimeoutError) as exc:
        log.error("Resend unreachable: %s", exc)
        raise
