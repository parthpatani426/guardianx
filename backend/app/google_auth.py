"""Google Sign-In: OAuth 2.0 authorization code flow with PKCE.

Google is used **only** to prove that the person controls an email address. GuardianX
keeps its own accounts, families and bearer tokens — there is no Google token in the
database, no Google session in the browser, and no profile data beyond the subject id,
the verified email and a display name.

Flow:

1. `GET /v1/auth/google/start` mints a 256-bit `state` and a PKCE verifier, stores only
   their hashes, and redirects to Google.
2. Google redirects back to `/v1/auth/google/callback` with `code` + `state`. The state is
   looked up, checked for expiry and single use, and the code is exchanged server-side
   (the client secret never reaches the browser).
3. The profile is matched by Google subject id, then by verified email, otherwise a new
   account and family are created.
4. Instead of putting the bearer token in a URL, the callback redirects to
   `/login#google=<one-time code>`. The SPA posts that code to
   `/v1/auth/google/exchange`, which returns exactly the same session payload as a
   password login. Codes expire in two minutes and work once.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import settings
from .deps import audit
from .models import Family, FamilyMember, OAuthFlow, User
from .security import hash_token
from .timeutil import utcnow

log = logging.getLogger("guardianx.google")

FLOW_TTL_SECONDS = 600
EXCHANGE_TTL_SECONDS = 120
SCOPES = "openid email profile"
# A value that can never match verify_password(), so password login cannot work for
# accounts that only ever signed in with Google.
UNUSABLE_PASSWORD = "!google-oauth"


def enabled() -> bool:
    return settings.google_enabled


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)[:96]
    challenge = _b64e(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def redirect_uri(request: Request) -> str:
    """The exact URI registered in Google Cloud Console."""
    if settings.google_redirect_uri:
        return settings.google_redirect_uri
    origin = settings.public_origin or str(request.base_url).rstrip("/")
    return f"{origin}/v1/auth/google/callback"


def start(db: Session, request: Request, purpose: str = "login") -> str:
    """Create the flow row and return the URL to send the browser to."""
    if not enabled():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Google sign-in is not configured on this server",
        )
    state = secrets.token_urlsafe(32)
    verifier, challenge = _pkce_pair()
    now = utcnow()
    db.add(
        OAuthFlow(
            purpose="register" if purpose == "register" else "login",
            state_hash=hash_token(state),
            code_verifier=verifier,
            redirect_uri=redirect_uri(request),
            expires_at=now + timedelta(seconds=FLOW_TTL_SECONDS),
        )
    )
    db.commit()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(request),
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "online",
        "prompt": "select_account",
        "include_granted_scopes": "true",
    }
    return f"{settings.google_auth_url}?{urllib.parse.urlencode(params)}"


def _http_json(url: str, data: dict | None = None, headers: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, method="POST" if body else "GET")
    request.add_header("Accept", "application/json")
    if body:
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:400].decode(errors="replace")
        log.warning("Google endpoint %s returned %s: %s", url, exc.code, detail)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Google rejected the sign-in attempt"
        ) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        log.warning("Google endpoint %s unreachable: %s", url, exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not reach Google. Try again shortly."
        ) from exc


def _profile_for(flow: OAuthFlow, code: str) -> dict:
    payload = _http_json(
        settings.google_token_url,
        {
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": flow.redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": flow.code_verifier,
        },
    )
    access_token = payload.get("access_token")
    if not access_token:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Google did not return an access token")
    return _http_json(
        settings.google_userinfo_url, headers={"Authorization": f"Bearer {access_token}"}
    )


def _user_for_profile(db: Session, profile: dict) -> tuple[User, bool]:
    sub = str(profile.get("sub") or "").strip()
    email = str(profile.get("email") or "").strip().lower()
    if not sub or not email:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Google did not share an email address"
        )
    if profile.get("email_verified") is False:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "That Google account's email is not verified"
        )

    user = db.query(User).filter(User.google_sub == sub).one_or_none()
    if user is not None:
        if user.disabled_at is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is disabled")
        return user, False

    # Verified email ownership lets an existing password account gain a Google sign-in
    # method without creating a second account for the same person.
    user = db.query(User).filter(User.email == email).one_or_none()
    created = user is None
    if user is None:
        if not settings.allow_registration:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "No GuardianX account uses that address and registration is closed",
            )
        user = User(
            email=email,
            display_name=(profile.get("name") or email.split("@")[0]).strip()[:120],
            password_hash=UNUSABLE_PASSWORD,
            auth_provider="google",
            google_sub=sub,
            email_verified_at=utcnow(),
        )
        db.add(user)
        db.flush()
        family = Family(name="My family", owner_user_id=user.id)
        db.add(family)
        db.flush()
        db.add(FamilyMember(family_id=family.id, user_id=user.id, role="owner"))
        audit(db, family.id, "auth.register", actor_user_id=user.id, provider="google")
    else:
        if user.disabled_at is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is disabled")
        user.google_sub = sub
        if user.email_verified_at is None:
            user.email_verified_at = utcnow()
        if user.auth_provider == "password":
            user.auth_provider = "password+google"
    return user, created


def finish(db: Session, request: Request, code: str, state: str, error: str = "") -> str:
    """Validate the callback and return the SPA redirect (never the token itself)."""
    flow = (
        db.query(OAuthFlow)
        .filter(OAuthFlow.state_hash == hash_token(state or ""), OAuthFlow.provider == "google")
        .one_or_none()
        if state
        else None
    )
    if flow is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown or missing sign-in state")
    if flow.consumed_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This sign-in link was already used")
    if flow.expires_at < utcnow():
        raise HTTPException(status.HTTP_410_GONE, "This sign-in link expired. Start again.")

    flow.consumed_at = utcnow()
    if error:
        db.commit()
        return "/login#google_error=" + urllib.parse.quote(
            "Google sign-in was cancelled" if error == "access_denied" else f"Google error: {error}"
        )
    if not code:
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Missing authorization code")

    profile = _profile_for(flow, code)
    user, _created = _user_for_profile(db, profile)

    exchange = secrets.token_urlsafe(32)
    flow.user_id = user.id
    flow.exchange_hash = hash_token(exchange)
    flow.exchange_expires_at = utcnow() + timedelta(seconds=EXCHANGE_TTL_SECONDS)
    families = (
        db.query(Family).join(FamilyMember, FamilyMember.family_id == Family.id)
        .filter(FamilyMember.user_id == user.id).all()
    )
    if families:
        audit(db, families[0].id, "auth.login", actor_user_id=user.id, provider="google")
    db.commit()
    return f"/login#google={exchange}"


def redeem(db: Session, exchange: str) -> User:
    """Trade the one-time code from the redirect for a real session token."""
    flow = (
        db.query(OAuthFlow)
        .filter(
            OAuthFlow.exchange_hash == hash_token(exchange or ""),
            OAuthFlow.provider == "google",
        )
        .one_or_none()
    )
    if flow is None or flow.user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That Google sign-in code is not valid")
    if flow.exchange_used_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That Google sign-in code was already used")
    if flow.exchange_expires_at is None or flow.exchange_expires_at < utcnow():
        raise HTTPException(status.HTTP_410_GONE, "That Google sign-in code expired. Sign in again")
    user = db.get(User, flow.user_id)
    if user is None or user.disabled_at is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account is not available")
    flow.exchange_used_at = utcnow()
    db.commit()
    return user
