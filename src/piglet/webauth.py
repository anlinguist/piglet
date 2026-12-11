"""Google sign-in and cookie sessions.

The flow: state + PKCE verifier sealed (Fernet: encrypted and authenticated) into a short-lived
cookie, so the browser that started sign-in is the only one that can finish it and the server
keeps no table of pending sign-ins for anyone to fill; the code exchanged server-side, OIDC
userinfo read once, and Google's tokens discarded. Two differences:

* **Who may sign in** (``spaces.may_use_app``): a verified email on the operator's access
  list (``ALLOWED_EMAILS``, or ``access_grants`` via ``piglet-admin access``; access.py), or
  someone already in a real space, or someone with a live invite; with demo spaces open to all
  (``DEMO_ENABLED=open``, the default), anyone with a verified Google account. Signing in never
  joins a space; invites are accepted in the app. A demo's stand-in partner can never sign in. Google's ``sub`` is bound on first
  sign-in and must match afterwards.
* **Sessions live in SQLite** (``web_sessions``): only the SHA-256 of the cookie value is
  stored. Every request re-checks ``may_use_app``, so removing someone from the access list,
  or from their last space, signs them out on their next request unless something else admits
  them. Space routes also check membership per request.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx2
from cryptography.fernet import Fernet, InvalidToken
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from .config import Settings
from .db import transaction
from .spaces import admits_email, create_user, get_user, may_use_app
from .logs import log_event

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

PENDING_TTL = 600
LAST_SEEN_WRITE_INTERVAL = 3600


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


def _is_google_photo(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and p.hostname == "lh3.googleusercontent.com" and len(url) < 1024


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    verified: bool
    given_name: str
    picture: str


RESERVED_DOMAIN = ".invalid"  # RFC 2606: stand-ins and deleted accounts live here; nobody signs in as one


def resolve_login(db: sqlite3.Connection, ident: GoogleIdentity,
                  allowed: frozenset[str] = frozenset(), demo: bool | str = False) -> str | None:
    """The user id this Google identity may sign in as, or None. Binds ``sub`` on first use.
    ``demo``: the demo mode (``Settings.demo_mode``; True is 'open': anyone verified may sign in)."""
    if not ident.verified:
        return None
    email = ident.email.strip().lower()
    if email.endswith(RESERVED_DOMAIN):
        return None
    with transaction(db):
        by_sub = db.execute("SELECT id FROM users WHERE google_sub = ?", (ident.sub,)).fetchone()
        if by_sub is not None:
            user_id = by_sub["id"]
        else:
            by_email = db.execute("SELECT id, google_sub, stand_in FROM users WHERE email = ?", (email,)).fetchone()
            if by_email is not None:
                if by_email["google_sub"] is not None or by_email["stand_in"]:
                    return None  # bound to a different Google account, or a demo's pretend partner
                user_id = by_email["id"]
            elif admits_email(db, email, allowed, demo):
                user_id = create_user(db, email, ident.given_name or email.split("@")[0]).id
            else:
                return None
            db.execute("UPDATE users SET google_sub = ? WHERE id = ?", (ident.sub, user_id))
        if not may_use_app(db, get_user(db, user_id), allowed, demo):
            return None
        db.execute("INSERT INTO user_profiles (user_id, given_name, picture) VALUES (?, ?, ?) "
                   "ON CONFLICT (user_id) DO UPDATE SET given_name = excluded.given_name, "
                   "picture = excluded.picture",
                   (user_id, ident.given_name[:80], ident.picture if _is_google_photo(ident.picture) else ""))
    return user_id


class WebAuth:
    def __init__(self, settings: Settings, google_client_secret: str, *,
                 http: httpx2.AsyncClient | None = None, clock: Callable[[], float] = time.time) -> None:
        self.s = settings
        self._secret = google_client_secret
        self._http = http
        self._clock = clock
        # Seals the sign-in cookie. A key per process: a sign-in that spans a restart just starts over.
        self._seal = Fernet(Fernet.generate_key())
        self._secure = settings.is_https
        self.session_cookie = "__Host-piglet_session" if self._secure else "piglet_session"
        self.state_cookie = "__Host-piglet_oauth" if self._secure else "piglet_oauth"

    def _cookie(self, resp: Response, name: str, value: str, max_age: int) -> None:
        resp.set_cookie(name, value, max_age=max_age, path="/", secure=self._secure,
                        httponly=True, samesite="lax")

    def _clear(self, resp: Response, name: str) -> None:
        resp.delete_cookie(name, path="/", secure=self._secure, httponly=True, samesite="lax")

    def fail(self, reason: str) -> RedirectResponse:
        resp = RedirectResponse(f"/app/?auth_error={reason}", status_code=302)
        self._clear(resp, self.state_cookie)
        return resp

    # --------------------------------------------------------------- login --
    def start(self) -> Response:
        state = secrets.token_urlsafe(32)
        verifier, challenge = _pkce_pair()
        sealed = self._seal.encrypt_at_time(json.dumps({"state": state, "verifier": verifier}).encode(),
                                            int(self._clock())).decode()
        query = urlencode({
            "client_id": self.s.google_client_id,
            "redirect_uri": self.s.google_callback_url,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        })
        resp = RedirectResponse(f"{GOOGLE_AUTH_URL}?{query}", status_code=302)
        self._cookie(resp, self.state_cookie, sealed, PENDING_TTL)
        return resp

    def take_pending(self, request: Request) -> str | None:
        """Check the callback's state against this browser's sealed cookie; returns the PKCE verifier.
        Every way out of the callback clears the cookie (``fail``, ``open_session``)."""
        state = request.query_params.get("state", "")
        sealed = request.cookies.get(self.state_cookie, "")
        if not state or not sealed:
            return None
        try:
            pending = json.loads(self._seal.decrypt_at_time(sealed.encode(), PENDING_TTL, int(self._clock())))
        except (InvalidToken, ValueError):
            return None
        if not isinstance(pending, dict) or not secrets.compare_digest(state, str(pending.get("state", ""))):
            return None
        verifier = pending.get("verifier")
        return verifier if isinstance(verifier, str) else None

    async def google_identity(self, code: str, verifier: str) -> GoogleIdentity:
        client = self._http or httpx2.AsyncClient(timeout=10)
        try:
            r = await client.post(GOOGLE_TOKEN_URL, data={
                "client_id": self.s.google_client_id,
                "client_secret": self._secret,
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": self.s.google_callback_url,
            }, headers={"Accept": "application/json"})
            r.raise_for_status()
            access = r.json().get("access_token")
            if not access:
                raise RuntimeError("no access_token from Google")
            u = await client.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access}"})
            u.raise_for_status()
            info = u.json()
            sub, email = str(info["sub"]), str(info.get("email", ""))
            if not sub or not email:
                raise RuntimeError("incomplete userinfo")
            return GoogleIdentity(sub=sub, email=email, verified=info.get("email_verified") is True,
                                  given_name=str(info.get("given_name") or info.get("name") or "")[:80],
                                  picture=str(info.get("picture") or ""))
        finally:
            if self._http is None:
                await client.aclose()

    def open_session(self, db: sqlite3.Connection, user_id: str, resp: Response) -> None:
        token = secrets.token_urlsafe(32)
        t = int(self._clock())
        with transaction(db):
            db.execute("DELETE FROM web_sessions WHERE expires_at <= ?", (t,))
            db.execute("INSERT INTO web_sessions (token_hash, user_id, created_at, last_seen, expires_at) "
                       "VALUES (?, ?, ?, ?, ?)", (_hash(token), user_id, t, t, t + self.s.session_ttl_seconds))
        self._clear(resp, self.state_cookie)
        self._cookie(resp, self.session_cookie, token, self.s.session_ttl_seconds)
        log_event(logger, logging.INFO, "app_login_ok", user_id=user_id)

    # ------------------------------------------------------------ sessions --
    def user_for(self, db: sqlite3.Connection, request: Request) -> str | None:
        if self.s.dev_no_auth_email:
            return self._dev_user(db)
        token = request.cookies.get(self.session_cookie)
        if not token:
            return None
        t = int(self._clock())
        row = db.execute("SELECT * FROM web_sessions WHERE token_hash = ?", (_hash(token),)).fetchone()
        # A session lasts session_ttl_seconds from sign-in, however much it's used.
        if row is None or row["expires_at"] <= t or row["created_at"] + self.s.session_ttl_seconds <= t:
            return None
        user = get_user(db, row["user_id"])
        if user is None or not may_use_app(db, user, self.s.allowed_emails, self.s.demo_mode):
            return None  # e.g. removed from the access list or their last space: revoked at once
        if t - row["last_seen"] > LAST_SEEN_WRITE_INTERVAL:
            with transaction(db):
                db.execute("UPDATE web_sessions SET last_seen = ? WHERE token_hash = ?", (t, row["token_hash"]))
        return row["user_id"]

    def session_hash(self, request: Request) -> str | None:
        """The stored hash of this request's session cookie (None without one)."""
        token = request.cookies.get(self.session_cookie)
        return _hash(token) if token else None

    def _dev_user(self, db: sqlite3.Connection) -> str:
        """Local dev without Google: act as DEV_NO_AUTH_EMAIL, creating the user on first use so the
        first-run setup can be tried."""
        email = self.s.dev_no_auth_email or ""
        row = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if row:
            return row["id"]
        with transaction(db):
            return create_user(db, email, email.split("@")[0]).id

    def logout(self, db: sqlite3.Connection, request: Request, resp: Response,
               push_endpoint: str | None = None) -> None:
        """End this session. Push subscriptions made in it go with it (a trigger, migration 0014);
        ``push_endpoint`` is this device's, sent by the app so an older unlinked one goes too."""
        token = request.cookies.get(self.session_cookie)
        if token:
            with transaction(db):
                row = db.execute("SELECT user_id FROM web_sessions WHERE token_hash = ?", (_hash(token),)).fetchone()
                if row is not None and push_endpoint:
                    db.execute("DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?",
                               (row["user_id"], push_endpoint))
                db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (_hash(token),))
        self._clear(resp, self.session_cookie)

    def check_origin(self, request: Request) -> bool:
        """Mutating requests must come from our own page, as JSON."""
        if request.headers.get("origin", "") != self.s.public_base_url:
            return False
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        return ctype == "application/json"


class BodyTooLarge(Exception):
    pass


async def read_body(request: Request, limit: int) -> bytes:
    """The request body, up to ``limit`` bytes. A larger one raises BodyTooLarge without being
    read (its Content-Length says so) or as soon as the stream passes the limit (chunked), so
    nothing over the cap is held in memory, and before any session lookup."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0  # the stream's running total still applies
    if declared > limit:
        raise BodyTooLarge
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise BodyTooLarge
    return bytes(buf)


def profile(db: sqlite3.Connection, user_id: str) -> dict[str, Any]:
    row = db.execute("SELECT given_name, picture FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
    return {"given_name": row["given_name"], "picture": row["picture"]} if row else {"given_name": "", "picture": ""}
