"""The Piglet HTTP server: Plaid webhooks, Google sign-in, and the app API.

Routes:
    GET  /healthz
    POST /plaid/webhook                          verified Plaid webhooks (see webhooks.py)
    GET  /app/auth/google/start | /callback      sign-in (see webauth.py)
    POST /app/auth/logout
    GET  /app/api/me                             user, their spaces, invites waiting for them
    POST /app/api/spaces                         {name}: create a space (you become its owner); with demos on,
                                                 full access only (me.account.can_create_space; access.py)
    POST /app/api/demo                           {timezone?}: your demo space, made and seeded on first call
                                                 -> {space_id, created} (demo.py); 404 unless the demo mode
                                                 lets you in (me.demo.enabled; spaces.may_use_demo)
    POST /app/api/invites/{id}/accept | /decline an invite to you
    GET  /app/api/passkeys                       your passkeys and whether this session is stepped up
    POST /app/api/passkeys/register/options | /register      add a passkey (WebAuthn)
    POST /app/api/passkeys/auth/options | /auth              passkey check: steps this session up
    DELETE /app/api/passkeys/{id}                remove one (needs step-up)
    GET  /                                       the public home page (landing.html)
    GET  /app/privacy                            the privacy policy (no sign-in needed)
    GET  /app/terms                              the terms of service (no sign-in needed)
    GET  /app/oauth                              the app, where a bank's OAuth sign-in returns to Plaid Link
    POST /app/api/privacy/consent                {version}: agree to the privacy policy
    GET  /app/api/account/deletion               what deleting your account would do, per space
    DELETE /app/api/account                      delete your account (needs step-up)

  Space routes, under /app/api/spaces/{space} (membership checked on every request):
    GET    ''                                    the space: members, invites, banks, accounts, your
                                                 "Getting started" steps (spaces.getting_started; none in a demo),
                                                 and space.joined_at: when you joined, if by invite (else null;
                                                 the app folds older log entries into "Earlier in …")
    PATCH  ''                                    {name}, owner only
    DELETE ''                                    delete the space and everything in it, owner only
    GET    /members/{id}/removal                 what leaving / removing would delete
    DELETE /members/{id}                         leave (your own id) or remove someone (owner)
    PATCH  /members/{id}                         {role}, owner only
    POST   /invites                              {email}, owner only; emailed through Resend when set up
    DELETE /invites/{id}                         revoke, owner only
    POST   /plaid/link-token                     start Plaid Link for a new bank ({kind: banks | investments})
    POST   /plaid/exchange                       finish Link: store the connection, queue its first sync
    POST   /connections/{id}/reconnect           Link update mode (re-auth or add new accounts), linker only
    POST   /connections/{id}/reconnected         update mode finished: clear the flag, sync
    DELETE /connections/{id}                     disconnect, linker only
    POST   /connections/{id}/refresh             sync now, and ask the bank for anything new (anyone who sees
                                                 its accounts; once an hour per bank, a few a day per space)
    PATCH  /accounts/{id}                        visibility / include_in_budget / hidden, linker only
    POST   /demo/reset                           a demo only: delete it and seed a fresh one -> {space_id}
    POST   /getting-started/dismiss              hide the "Getting started" card (you, this space)
    GET    /piggy-banks?month=&view=             this month's piggy banks (the budget); view=month (default),
                                                 week (every piggy bank by week) or mine (your own views):
                                                 rows get a ``view`` (window, share, spent, left) for week and
                                                 pay period lenses, and the result says whether you have
                                                 saved views (piggy_views.apply). Views change only by
                                                 accepting Piglet's my_view proposal; there's no PUT.
                                                 In your own order (piggy_views.in_order). This month
                                                 also lists the goals you see (kind save / pay_down,
                                                 with ``goal``: goals.for_person): the space's on
                                                 shared accounts and your own private ones, and
                                                 ``pools``: the pools with goals you can see (the
                                                 space's, and your own), with any shortfall.
    PUT    /piggy-banks/order                    {ids}: your own order of the piggy banks on home; nobody
                                                 else's changes (piggy_banks.position stays the space's)
    GET    /piggy-banks/to-sort?month=           purchases in shared categories nobody has sorted yet
    GET    /piggy-banks/recap?month=             how a month ended per piggy bank, and next month's refill
    GET    /recurring                            subscriptions and bills in your view
    PATCH  /recurring/{id}                       {choice: cancelled | not_recurring | paid_back | not_paid_back | undo}
    GET    /piggy-banks/{id}?month=&view=        one piggy bank: its purchases and moves (and its lens, as above);
                                                 for a goal you see, its progress, projections and balance history
    POST   /piggy-banks/{id}/set-aside           {amount_minor, take_back?}: set money aside for a pool goal you
                                                 see, or take it back, yourself (goals.set_aside: free money
                                                 only; a private goal only by its owner) -> {pool, goal}
    GET    /categories                           the space's categories and the piggy bank each feeds
    GET    /forecast                             the space's cash-flow forecast (shared checking)
    PATCH  /transactions/{id}                    {category_id}, {budget_excluded}, {splits} and/or {piggy_bank_id} (any
                                                 piggy bank; "" for its category's), by anyone who can see it
    ...plus the conversation routes in chat_routes.py (attachments among them: attachments.py)

Every /app/api route goes through ``_api``: Host check, the user from the
session only (never the body), Origin + JSON content type on mutating calls, a body size
cap, and a generic error for anything unexpected. Space routes also require membership of
the space in the path; for anyone else the space doesn't exist (404). Handlers are
synchronous and run on a worker thread with their own SQLite connection.

Creating or joining a space and connecting a bank also need consent to the privacy policy
(``consent``, privacy.py).

The app locks: every route except the passkey ones needs this session unlocked by a passkey
check in the last minute, kept open by the app's requests while it's on screen (``POST
/session/keepalive``); otherwise 403 ``{"code": "locked"}`` and the app shows its lock screen. The
app calls ``POST /session/lock`` when it starts, so opening it fresh always locks. The lock and
step-up apply only to people in at least one real (standard) space (``Passkeys.applies``):
someone only in demos, or in no space yet, is never asked for a passkey, and once they're in a
real space the whole session locks, demo included.

Demo spaces (``kind = 'demo'``, demo.py) refuse inviting, managing members and anything to do
with banks with 403 ``{"code": "demo"}``; leaving one deletes it, and deleting or resetting one
needs no passkey check (it's made-up data).

Sensitive actions (Plaid Link, disconnecting a bank, invites, role changes, removing
someone, deleting a space or your account) call ``step_up``: without a passkey check in this session in the
last few minutes they get 403 ``{"code": "passkey_required"}``, and the app asks for Face ID
and retries (passkeys.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
import zoneinfo
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import anyio
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import Scope as AsgiScope

from . import demo, queries, recurring
from .config import Settings
from .crypto import CredentialBox
from .db import connect, migrate, transaction
from . import forecast, goals, income, piggy_banks, piggy_views, planning, privacy, purge, splits
from .spaces import (
    AccessError, DemoRestricted, audit, accept_invite, create_space, decline_invite, get_user, invite, invites_for_space,
    dismiss_getting_started, getting_started, is_demo, joined_by_invite_at, may_create_space, may_use_demo,
    member_roles, members, pending_invites_for,
    refuse_in_demo, rename_space,
    revoke_invite, role, set_account_visibility, set_large_txn_threshold, set_role, space_summaries,
)
from .ids import check_id, valid_id
from .logs import log_event
from .providers.base import BankProvider, ProviderError
from .scope import Audience, scope_for
from .sync import LINK_KINDS, AlreadyLinked, missing_products, LinkedAccountHint, disconnect, link_connection
from .webauth import BodyTooLarge, WebAuth, profile, read_body, resolve_login
from .webhooks import PlaidWebhookVerifier, WebhookKeyStore, WebhookRejected, handle
from .chat import ChatRunner, Hub
from .chat_routes import build_chat_routes
from .classifier import ClassifierBackend
from .worker import SyncWorker
from . import webpush
from .passkeys import Locked, Passkeys, RelyingParty, StepUpRequired
from .proactive import Proactive
from .webpush import WebPush
from .mailer import Mailer
from .message_push import MessagePush
from .views import entry_view
from .attachments import Store, files_dir

logger = logging.getLogger(__name__)
REFRESH_COOLDOWN = 3600   # a bank can be checked once an hour (Plaid bills each refresh)
REFRESHES_PER_DAY = 10
INVITE_EMAILS_PER_DAY = 10              # per inviter: invites emailed from Piglet's sender domain
INVITE_EMAILS_PER_ADDRESS_PER_DAY = 3   # per address invited, whoever invites it

MAX_BODY = 16 * 1024
MAX_WEBHOOK_BODY = 64 * 1024
_TIMEZONES = zoneinfo.available_timezones()

WEB_DIST = Path(__file__).parent / "web_dist"

# The app's Content Security Policy. Scripts are our own bundle plus exactly Plaid Link's
# loader (which Plaid requires to load from its CDN); Link runs in a cdn.plaid.com iframe and
# talks to Plaid's API hosts. React and Radix set inline style attributes.
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://cdn.plaid.com/link/v2/stable/link-initialize.js",
    "style-src 'self' 'unsafe-inline'",
    # blob: is the composer's preview of a photo before it's uploaded (URL.createObjectURL).
    "img-src 'self' data: blob: https://lh3.googleusercontent.com",
    "font-src 'self'",
    "connect-src 'self' https://cdn.plaid.com https://production.plaid.com https://sandbox.plaid.com",
    "frame-src https://cdn.plaid.com",
    "manifest-src 'self'",
    "worker-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self' https://accounts.google.com",
    "frame-ancestors 'none'",
])


class _Static(StaticFiles):
    """Built frontend: hashed assets cache forever, everything else revalidates."""

    async def get_response(self, path: str, scope: AsgiScope) -> Response:
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if path.startswith("assets/")
                                         else "no-cache")
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Ctx:
    db: sqlite3.Connection
    user_id: str
    space_id: str           # '' on routes outside a space
    body: dict[str, Any]
    params: dict[str, str] = field(default_factory=dict)
    session: str | None = None  # hash of the session cookie (passkey step-up is per session)


Handler = Callable[[Ctx], Any]


def _err(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


@dataclass
class Services:
    settings: Settings
    provider: BankProvider
    box: CredentialBox
    auth: WebAuth
    worker: SyncWorker
    verifier: PlaidWebhookVerifier | None
    hub: Hub = field(default_factory=lambda: Hub())
    runner: ChatRunner | None = None       # None: no Anthropic key, agent off
    classifier: ClassifierBackend | None = None
    demo_classifier: ClassifierBackend | None = None  # demo spaces' reply classifier (DEMO_AGENT_MODEL)
    push: WebPush | None = None            # None: no VAPID key, notifications off
    mailer: Mailer | None = None           # None: no Resend key or sender, invites aren't emailed
    messages: MessagePush | None = None    # pushes people's messages in shared conversations (no VAPID: off)
    proactive: Proactive | None = None
    passkeys: Passkeys | None = None       # None: no step-up (tests, local dev without Google)
    require_consent: bool = False          # privacy policy consent before collecting data (on in make_services)
    files: Store | None = None             # attachments in conversations (attachments.py); None: off


def build_app(svc: Services) -> Starlette:
    s = svc.settings
    expected_host = urlparse(s.public_base_url).netloc

    def db_open() -> sqlite3.Connection:
        return connect(s.db_path)

    def host_ok(request: Request) -> bool:
        return request.headers.get("host", "") == expected_host

    # ------------------------------------------------------------------ api --
    def _api(handler: Handler, *, mutating: bool, space: bool = True, lockable: bool = True) -> Callable[[Request], Any]:
        async def endpoint(request: Request) -> Response:
            if not host_ok(request):
                return _err(400, "bad host")
            if mutating and not svc.auth.check_origin(request):
                return _err(403, "bad origin")
            body: dict[str, Any] = {}
            if mutating:
                try:
                    raw = await read_body(request, MAX_BODY)
                except BodyTooLarge:
                    return _err(413, "request too large")
                try:
                    parsed = json.loads(raw) if raw else {}
                except ValueError:
                    return _err(400, "invalid JSON")
                if not isinstance(parsed, dict):
                    return _err(400, "expected a JSON object")
                body = parsed

            def run() -> Response:
                db = db_open()
                try:
                    user_id = svc.auth.user_for(db, request)
                    if user_id is None:
                        return _err(401, "sign in required")
                    if lockable and svc.passkeys is not None:  # the app lock (passkeys.py)
                        svc.passkeys.require_unlocked(db, user_id, svc.auth.session_hash(request))
                    sid = ""
                    if space:
                        sid = request.path_params.get("space", "")
                        if not valid_id(sid, "sp") or role(db, sid, user_id) is None:
                            return _err(404, "space not found")
                        demo.touch(db, sid, user_id)  # a demo in use isn't swept
                    result = handler(Ctx(db, user_id, sid, body, {**request.query_params, **request.path_params},
                                         svc.auth.session_hash(request)))
                    return result if isinstance(result, Response) else JSONResponse(result)
                except ApiError as e:
                    return _err(e.status, str(e))
                except StepUpRequired as e:
                    return _err(403, str(e), code="passkey_required", hasPasskey=e.has_passkey)
                except Locked as e:
                    return _err(403, str(e), code="locked", hasPasskey=e.has_passkey)
                except privacy.ConsentRequired as e:
                    return _err(403, str(e), code="consent_required")
                except DemoRestricted as e:  # the app offers a share link instead of an invite
                    return _err(403, str(e), code="demo")
                except AccessError as e:
                    return _err(403, str(e))
                except AlreadyLinked as e:
                    return _err(409, str(e))
                except (ValueError, queries.QueryError) as e:
                    return _err(400, str(e))
                except ProviderError as e:
                    return _err(502, str(e))
                except Exception as e:
                    log_event(logger, logging.ERROR, "api_error", path=request.url.path, exc=type(e).__name__)
                    return _err(500, "internal error")
                finally:
                    db.close()

            return await anyio.to_thread.run_sync(run)
        return endpoint

    def _connection(c: Ctx, *, linker_only: bool) -> sqlite3.Row:
        cid = check_id(c.params.get("id"), "conn")
        row = c.db.execute("SELECT * FROM connections WHERE id = ? AND space_id = ?",
                           (cid, c.space_id)).fetchone()
        if row is None:
            raise ApiError(404, "connection not found")
        if linker_only and row["owner_user_id"] != c.user_id:
            raise AccessError("only the person who linked this bank can do that")
        return row

    def step_up(c: Ctx) -> None:
        """Sensitive actions need a passkey check in the last few minutes (passkeys.py)."""
        if svc.passkeys is not None:
            svc.passkeys.require_step_up(c.db, c.user_id, c.session)

    def no_demo(c: Ctx, doing: str) -> None:
        """Refused in a demo space, before anything else (a passkey check, say) is asked for."""
        refuse_in_demo(c.db, c.space_id, doing)

    def consent(c: Ctx) -> None:
        """Nothing is collected (spaces joined, banks connected) before the privacy policy is agreed to."""
        if svc.require_consent:
            privacy.require(c.db, c.user_id)

    def privacy_consent(c: Ctx) -> dict[str, Any]:
        privacy.accept(c.db, c.user_id, c.body.get("version"))
        return privacy.status(c.db, c.user_id)

    def account_deletion(c: Ctx) -> dict[str, Any]:
        return {"spaces": purge.account_deletion_plan(c.db, c.user_id)}

    def delete_account(c: Ctx) -> dict[str, Any]:
        step_up(c)
        for sid in purge.delete_account(c.db, svc.provider, svc.box, c.user_id):
            _drop_live(sid, c.user_id)
        return {"ok": True}

    def _passkeys() -> Passkeys:
        if svc.passkeys is None:
            raise ApiError(404, "passkeys aren't enabled here")
        return svc.passkeys

    def passkey_status(c: Ctx) -> dict[str, Any]:
        return _passkeys().status(c.db, c.user_id, c.session)

    def passkey_register_options(c: Ctx) -> dict[str, Any]:
        return {"options": _passkeys().registration_options(c.db, c.user_id, c.session)}

    def passkey_register(c: Ctx) -> dict[str, Any]:
        return {"passkey": _passkeys().register(c.db, c.user_id, c.session, c.body.get("credential"),
                                                 str(c.body.get("name") or ""))}

    def passkey_auth_options(c: Ctx) -> dict[str, Any]:
        return {"options": _passkeys().authentication_options(c.db, c.user_id, c.session)}

    def passkey_auth(c: Ctx) -> dict[str, Any]:
        _passkeys().authenticate(c.db, c.user_id, c.session, c.body.get("credential"))
        return {"ok": True}

    def passkey_remove(c: Ctx) -> dict[str, Any]:
        _passkeys().remove(c.db, c.user_id, c.session, str(c.params.get("id") or ""))
        return {"ok": True}

    def me(c: Ctx) -> dict[str, Any]:
        user = get_user(c.db, c.user_id)
        last = c.db.execute("SELECT last_space_id FROM user_profiles WHERE user_id = ?", (c.user_id,)).fetchone()
        return {
            "user": {"id": user.id, "email": user.email, "display_name": user.display_name,
                     **profile(c.db, c.user_id)},
            "spaces": space_summaries(c.db, c.user_id),
            "account": {"can_create_space": may_create_space(c.db, user, s.allowed_emails, s.demo_mode)
                        or user.email == s.dev_no_auth_email},
            # Whether the demo is open to you (DEMO_ENABLED: everyone, the access list, or nobody).
            "demo": {"enabled": may_use_demo(c.db, user, s.allowed_emails, s.demo_mode),
                     "space_id": demo.demo_for(c.db, c.user_id)},
            "last_space_id": last["last_space_id"] if last else None,
            "invites": [{"id": r["id"], "space_name": r["space_name"], "invited_by": r["invited_by_name"],
                         "expires_at": r["expires_at"]} for r in pending_invites_for(c.db, user.email)],
            "agent": {"available": svc.runner is not None},
            "push": {"available": svc.push is not None,
                     "public_key": svc.push.public_key if svc.push else None,
                     "subscriptions": webpush.count(c.db, c.user_id)},
            # Whether the lock and step-up apply to you: only once you're in a real space.
            "passkeys": {"required": bool(svc.passkeys and svc.passkeys.applies(c.db, c.user_id)),
                         "count": svc.passkeys.count(c.db, c.user_id) if svc.passkeys else 0},
            "privacy": {**privacy.status(c.db, c.user_id),
                        **({} if svc.require_consent else {"accepted": True})},
        }

    def push_subscribe(c: Ctx) -> dict[str, Any]:
        if svc.push is None:
            raise ApiError(503, "notifications aren't set up on this server")
        sub = webpush.parse_subscription(c.body)
        if sub is None:
            raise ApiError(400, "invalid subscription")
        return {"subscriptions": webpush.subscribe(c.db, c.user_id, sub, c.session)}

    def push_unsubscribe(c: Ctx) -> dict[str, Any]:
        endpoint = c.body.get("endpoint")
        if not isinstance(endpoint, str):
            raise ApiError(400, "endpoint is required")
        webpush.unsubscribe(c.db, c.user_id, endpoint)
        return {"ok": True}

    def push_test(c: Ctx) -> dict[str, Any]:
        if svc.push is None:
            raise ApiError(503, "notifications aren't set up on this server")
        results = svc.push.send(c.db, c.user_id, "Piglet", "Notifications are working.")
        return {"results": [{"host": r.host, "status": r.status, "removed": r.removed} for r in results]}

    def new_space(c: Ctx) -> dict[str, Any]:
        consent(c)
        user = get_user(c.db, c.user_id)
        if not (may_create_space(c.db, user, s.allowed_emails, s.demo_mode) or user.email == s.dev_no_auth_email):
            raise AccessError("Creating a space isn't open to everyone yet. You can try the demo, "
                              "or join a space someone invites you to.")
        tz = c.body.get("timezone")
        tz = tz if isinstance(tz, str) and tz in _TIMEZONES else "UTC"
        sid = create_space(c.db, c.body.get("name"), user, timezone=tz)  # type: ignore[arg-type]
        return {"space_id": sid}

    def open_demo(c: Ctx) -> dict[str, Any]:
        """Your demo space: the one you have, else a new one seeded with made-up data."""
        user = get_user(c.db, c.user_id)
        if not may_use_demo(c.db, user, s.allowed_emails, s.demo_mode):
            raise ApiError(404, "the demo isn't available here")
        consent(c)
        tz = c.body.get("timezone")
        sid, created = demo.get_or_create(c.db, user,
                                          timezone=tz if isinstance(tz, str) and tz in _TIMEZONES else "UTC")
        return {"space_id": sid, "created": created}

    def reset_demo(c: Ctx) -> dict[str, Any]:
        """Delete this demo and seed a fresh one (a new space id: the app switches to it)."""
        row = c.db.execute("SELECT kind, demo_for, timezone FROM spaces WHERE id = ?", (c.space_id,)).fetchone()
        if row["kind"] != "demo" or row["demo_for"] != c.user_id:
            raise ApiError(400, "only your own demo can be reset")
        if not may_use_demo(c.db, get_user(c.db, c.user_id), s.allowed_emails, s.demo_mode):
            raise ApiError(404, "the demo isn't available here")  # it can still be deleted
        purge.delete_demo(c.db, c.space_id, reason="reset")
        _drop_live(c.space_id, None)
        sid, _ = demo.get_or_create(c.db, get_user(c.db, c.user_id), timezone=row["timezone"])
        return {"space_id": sid}

    def answer_invite(accept: bool) -> Handler:
        def h(c: Ctx) -> dict[str, Any]:
            user = get_user(c.db, c.user_id)
            if accept:
                consent(c)
                sid = accept_invite(c.db, c.params.get("id"), user)
                _space_changed(sid)
                return {"space_id": sid}
            decline_invite(c.db, c.params.get("id"), user)
            return {"ok": True}
        return h

    def space_detail(c: Ctx) -> dict[str, Any]:
        hh = c.db.execute("SELECT id, name, kind, currency, timezone, large_txn_minor FROM spaces WHERE id = ?",
                          (c.space_id,)).fetchone()
        with transaction(c.db):
            c.db.execute("INSERT INTO user_profiles (user_id, last_space_id) VALUES (?, ?) ON CONFLICT (user_id) "
                         "DO UPDATE SET last_space_id = excluded.last_space_id", (c.user_id, c.space_id))
        scope = scope_for(c.db, Audience(c.space_id, c.user_id))
        accounts = queries.accounts(c.db, scope)
        visible_conns = {a["connection_id"] for a in accounts}
        conns = c.db.execute(
            "SELECT c.id, c.institution_name, c.status, c.status_detail, c.last_synced_at, "
            "c.new_accounts_available, c.owner_user_id, u.display_name AS linked_by, "
            "c.refreshed_at, r.display_name AS refreshed_by, c.products "
            "FROM connections c JOIN users u ON u.id = c.owner_user_id LEFT JOIN users r ON r.id = c.refreshed_by "
            "WHERE c.space_id = ? AND c.status != 'disconnected' ORDER BY c.created_at",
            (c.space_id,)).fetchall()
        # Hidden accounts are out of every scope, but the linker still needs them to unhide.
        hidden = c.db.execute(
            "SELECT a.id, a.name, a.mask, a.type FROM accounts a JOIN connections cn ON cn.id = a.connection_id "
            "WHERE a.space_id = ? AND a.hidden = 1 AND cn.owner_user_id = ?",
            (c.space_id, c.user_id)).fetchall()
        my_role = role(c.db, c.space_id, c.user_id)
        roles = member_roles(c.db, c.space_id)
        return {
            "space": {**dict(hh), "role": my_role, "joined_at": joined_by_invite_at(c.db, c.space_id, c.user_id)},
            "members": [{"id": m.id, "display_name": m.display_name, "email": "" if m.stand_in else m.email,
                         "role": roles[m.id], "picture": profile(c.db, m.id)["picture"],
                         "stand_in": m.stand_in}  # a demo's pretend partner
                        for m in members(c.db, c.space_id)],
            "pending_invites": ([{"id": r["id"], "email": r["email"], "expires_at": r["expires_at"]}
                         for r in invites_for_space(c.db, c.space_id)] if my_role == "owner" else []),
            "connections": [
                {**{k: r[k] for k in ("id", "institution_name", "status", "status_detail", "last_synced_at",
                                       "linked_by", "refreshed_at", "refreshed_by")},
                 "new_accounts_available": bool(r["new_accounts_available"]),
                 # Linked before card and loan details were asked for, and it has a card or loan.
                 "card_details_missing": bool(missing_products(r["products"])) and any(
                     a["connection_id"] == r["id"] and a["type"] in ("credit", "loan") for a in accounts),
                 "mine": r["owner_user_id"] == c.user_id}
                for r in conns if r["owner_user_id"] == c.user_id or r["id"] in visible_conns],
            "accounts": [{**a, "mine": a["linked_by_id"] == c.user_id} for a in accounts],
            "hidden_accounts": [dict(r) for r in hidden],
            # The "Getting started" card, for you in this space (None in a demo).
            "getting_started": getting_started(c.db, c.space_id, c.user_id),
        }

    def dismiss_getting_started_card(c: Ctx) -> dict[str, Any]:
        dismiss_getting_started(c.db, c.space_id, c.user_id)
        return {"ok": True}

    def patch_space(c: Ctx) -> dict[str, Any]:
        if "name" in c.body:
            rename_space(c.db, c.space_id, c.user_id, c.body["name"])
            _space_changed(c.space_id)
        if "large_txn_minor" in c.body:
            set_large_txn_threshold(c.db, c.space_id, c.user_id, c.body["large_txn_minor"])
        return {"ok": True}

    def delete_space(c: Ctx) -> dict[str, Any]:
        if not is_demo(c.db, c.space_id):  # a demo is made-up data: no passkey check to delete it
            step_up(c)
        purge.delete_space(c.db, svc.provider, svc.box, c.space_id, c.user_id)
        _drop_live(c.space_id, None)
        return {"ok": True}

    def removal_preview(c: Ctx) -> dict[str, Any]:
        target = check_id(c.params.get("id"), "usr")
        if target != c.user_id and role(c.db, c.space_id, c.user_id) != "owner":
            raise AccessError("only an owner of this space can remove people")
        if role(c.db, c.space_id, target) is None:
            raise ApiError(404, "that person isn't in this space")
        return purge.what_leaving_removes(c.db, c.space_id, target)

    def remove_member(c: Ctx) -> dict[str, Any]:
        target = check_id(c.params.get("id"), "usr")
        if is_demo(c.db, c.space_id) and target == c.user_id:  # leaving a demo deletes it
            purge.delete_space(c.db, svc.provider, svc.box, c.space_id, c.user_id)
            _drop_live(c.space_id, None)
            return {"ok": True, "deleted": True}
        no_demo(c, "remove anyone (to leave, delete the demo)")
        step_up(c)
        purge.remove_member(c.db, svc.provider, svc.box, c.space_id, c.user_id, target)
        _drop_live(c.space_id, target)
        _space_changed(c.space_id)
        return {"ok": True}

    def patch_member(c: Ctx) -> dict[str, Any]:
        no_demo(c, "change anyone's role")
        step_up(c)
        set_role(c.db, c.space_id, c.user_id, check_id(c.params.get("id"), "usr"), str(c.body.get("role")))
        _space_changed(c.space_id)
        return {"ok": True}

    def revoke(c: Ctx) -> dict[str, Any]:
        no_demo(c, "invite people")
        revoke_invite(c.db, c.space_id, c.user_id, c.params.get("id"))
        return {"ok": True}

    def relock(c: Ctx) -> dict[str, Any]:
        """The app calls this when it starts, so opening it fresh always asks for Face ID."""
        if svc.passkeys is not None:
            svc.passkeys.relock(c.db, c.session)
        return {"ok": True}

    def _space_changed(space_id: str) -> None:
        """Tell everyone's open app that who's in the space (or its name) changed, so names,
        "You and Piglet" vs shared, and member counts refresh (called from a worker thread)."""
        anyio.from_thread.run_sync(svc.hub.publish, Audience(space_id), {"type": "space"})

    def _drop_live(space_id: str, user_id: str | None) -> None:
        """Close live-update streams for someone who just lost access (called from a worker thread)."""
        anyio.from_thread.run_sync(svc.hub.drop, space_id, user_id)

    def _this_month(c: Ctx) -> str:
        """This month in the space's timezone."""
        return datetime.now(ZoneInfo(
            c.db.execute("SELECT timezone FROM spaces WHERE id = ?", (c.space_id,)).fetchone()[0])).strftime("%Y-%m")

    def _pig_month(c: Ctx) -> str:
        """?month=, else this month in the space's timezone."""
        return c.params.get("month") or _this_month(c)

    def _pig_view(c: Ctx, st: dict[str, Any]) -> dict[str, Any]:
        """``?view=month|week|mine`` (default month): the piggy banks as this person views them
        (piggy_views.apply). Only the session user's own views and pay schedule are read."""
        try:
            return piggy_views.apply(c.db, scope_for(c.db, Audience(c.space_id)), c.user_id, st,
                                     c.params.get("view") or "month", piggy_views.space_today(c.db, c.space_id))
        except piggy_views.ViewError as e:
            raise ApiError(400, str(e)) from None

    def piggy_bank_status(c: Ctx) -> dict[str, Any]:
        """The space's piggy banks (as this person views them) and, this month, the goals this
        person sees (goals.for_person: the space's, and their own private ones, from the session
        user, never a parameter), all in their own order."""
        st = _pig_view(c, piggy_banks.status(c.db, scope_for(c.db, Audience(c.space_id)), _pig_month(c)))
        mine = goals.for_person(c.db, c.space_id, c.user_id, c.params.get("view") or "month",
                                piggy_views.space_today(c.db, c.space_id), st["month"])
        st["piggy_banks"] = piggy_views.in_order(c.db, c.space_id, c.user_id, [*st["piggy_banks"], *mine])
        # The pools this person may see (the space's, and their own), for home's shortfall line.
        st["pools"] = ([p.view() for p in goals.pools_for(c.db, scope_for(c.db, Audience(c.space_id, c.user_id)))]
                       if mine else [])
        # Income against the plan: the space's, the same for every member (income.py).
        st["income"] = income.month_plan(c.db, c.space_id, st["month"], piggy_views.space_today(c.db, c.space_id))
        return st

    def piggy_bank_order(c: Ctx) -> dict[str, Any]:
        """The session user's own order of the piggy banks on their home. Nobody else's changes,
        so there's no live event."""
        try:
            ids = piggy_views.save_order(c.db, c.space_id, c.user_id, c.body.get("ids"), _this_month(c))
        except piggy_views.ViewError as e:
            raise ApiError(400, str(e)) from None
        return {"ok": True, "ids": ids}

    def piggy_bank_detail(c: Ctx) -> dict[str, Any]:
        goal = _goal_detail(c)
        if goal is not None:
            return goal
        out = piggy_banks.detail(c.db, scope_for(c.db, Audience(c.space_id)), c.params["id"], _pig_month(c))
        if out is None:
            raise ApiError(404, "piggy bank not found")
        st = _pig_view(c, {"month": out["month"], "piggy_banks": [out["piggy_bank"]]})
        return {**out, "piggy_bank": st["piggy_banks"][0], "view": st["view"]}

    def _goal_detail(c: Ctx) -> dict[str, Any] | None:
        """A goal this person sees, with its balance history, through their lens; None if the id
        isn't one (a goal that's someone else's private one is the same as none: 404 below)."""
        today = piggy_views.space_today(c.db, c.space_id)
        try:
            g = goals.get(c.db, scope_for(c.db, Audience(c.space_id, c.user_id)), c.params["id"])
        except goals.GoalError:
            return None
        view = c.params.get("view") or "month"
        if view not in piggy_views.VIEWS:
            raise ApiError(400, "view must be month, week or mine")
        schedule = piggy_views.pay_schedule(c.db, c.user_id)
        lens = ("month" if view == "month" else "week" if view == "week"
                else piggy_views.lens_for(piggy_views.saved_views(c.db, c.space_id, c.user_id), g["id"]))
        if lens == "pay_period" and schedule is None:
            lens = "month"
        row = goals.tile(c.db, g, today, lens, schedule, history=True)
        return {"month": today.strftime("%Y-%m"), "currency": row["goal"]["currency"], "piggy_bank": row,
                "purchases": [], "moves": [], "view": None,
                "pay_schedule": piggy_views.describe_schedule(schedule) if schedule else None}

    def goal_set_aside(c: Ctx) -> dict[str, Any]:
        """A person sets money aside for a pool goal, or takes some back, themselves: no proposal,
        since they're the one deciding. Their own scope, so another person's private goal is a 404."""
        take_back = c.body.get("take_back", False)
        if not isinstance(take_back, bool):
            raise ApiError(400, "take_back must be true or false")
        scope = scope_for(c.db, Audience(c.space_id, c.user_id))
        today = piggy_views.space_today(c.db, c.space_id)
        try:
            g = goals.get(c.db, scope, c.params["id"])
            pool = goals.set_aside(c.db, scope, c.user_id, g["id"], c.body.get("amount_minor"), today, take_back=take_back)
        except goals.GoalError as e:
            raise ApiError(404 if str(e) == "goal not found" else 400, str(e)) from None
        anyio.from_thread.run_sync(svc.hub.publish, goals.audience_of(c.db, g) or Audience(c.space_id, c.user_id),
                                   {"type": "budget"})
        row = goals.tile(c.db, goals.get(c.db, scope, g["id"]), today, "month", None)
        return {"ok": True, "pool": pool, "goal": row["goal"]}

    def list_categories(c: Ctx) -> dict[str, Any]:
        """Each category with the piggy banks it feeds (several when it's shared between them)."""
        rows = c.db.execute(
            """SELECT c.id, c.name, c.grp, p.id AS piggy_bank_id, p.name AS piggy_bank
               FROM categories c
               LEFT JOIN piggy_bank_categories pc ON pc.category_id = c.id
               LEFT JOIN piggy_banks p ON p.id = pc.piggy_bank_id AND p.removed_from IS NULL
               WHERE c.space_id = ? AND c.archived = 0 ORDER BY c.name, p.position""", (c.space_id,)).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            cat = out.setdefault(r["id"], {"id": r["id"], "name": r["name"], "group": r["grp"], "piggy_banks": []})
            if r["piggy_bank_id"]:
                cat["piggy_banks"].append({"id": r["piggy_bank_id"], "name": r["piggy_bank"]})
        return {"categories": list(out.values())}

    def piggy_bank_recap(c: Ctx) -> dict[str, Any]:
        return piggy_banks.recap(c.db, scope_for(c.db, Audience(c.space_id)), str(c.params.get("month") or ""))

    def get_forecast(c: Ctx) -> dict[str, Any]:
        """The space's cash-flow forecast (forecast.py): its shared checking, the same for everyone."""
        f = forecast.forecast(c.db, scope_for(c.db, Audience(c.space_id)), piggy_views.space_today(c.db, c.space_id))
        if f is not None:
            f.pop("account_ids")
        return {"forecast": f}

    def list_recurring(c: Ctx) -> dict[str, Any]:
        """Subscriptions and bills in the person's own view (shared accounts and their private ones)."""
        scope = scope_for(c.db, Audience(c.space_id, c.user_id))
        cur = c.db.execute("SELECT currency FROM spaces WHERE id = ?", (c.space_id,)).fetchone()[0]

        def rows(kind: str) -> list[dict[str, Any]]:
            return [{"id": r["id"], "merchant": r["merchant_name"], "cadence": r["cadence"],
                     "amount_minor": r["last_amount_minor"], "currency": r["currency"], "variable": r["amount_kind"] == "variable",
                     "next": r["next_expected_date"], "last": r["last_date"], "stale": r["status"] == "stale",
                     "paid_back": bool(r["paid_back"]), "category": r["category"],
                     "monthly_minor": recurring.monthly_minor(r["cadence"], r["last_amount_minor"]),
                     "account": r["account"] + (f" ••{r['mask']}" if r["mask"] else "")}
                    for r in queries.recurring(c.db, scope, include_stale=True, kind=kind)]
        return {"currency": cur, "subscriptions": rows("subscriptions"), "bills": rows("bills")}

    def patch_recurring(c: Ctx) -> dict[str, Any]:
        """Someone says a subscription was cancelled, isn't one, or is paid back by work."""
        sid = check_id(c.params.get("id"), "rec")
        row = c.db.execute("SELECT account_id FROM recurring_series WHERE id = ? AND space_id = ?",
                           (sid, c.space_id)).fetchone()
        if row is None or not scope_for(c.db, Audience(c.space_id, c.user_id)).allows(row["account_id"]):
            raise ApiError(404, "not found")
        choice = c.body.get("choice")
        if choice not in recurring.CHOICES:
            raise ValueError("choice must be cancelled, not_recurring, paid_back, not_paid_back or undo")
        with transaction(c.db):
            recurring.set_choice(c.db, sid, choice)
            audit(c.db, c.space_id, c.user_id, "recurring_choice", series_id=sid, choice=choice)
        anyio.from_thread.run_sync(svc.hub.publish, Audience(c.space_id), {"type": "budget"})
        return {"ok": True}

    def purchases_to_sort(c: Ctx) -> dict[str, Any]:
        return {"purchases": piggy_banks.to_sort(c.db, scope_for(c.db, Audience(c.space_id)), _pig_month(c))}

    def patch_transaction(c: Ctx) -> dict[str, Any]:
        """A member sorts a purchase themselves: no proposal, since they're the one deciding.
        Only transactions in their own view (shared accounts and their private ones)."""
        scope = scope_for(c.db, Audience(c.space_id, c.user_id))
        tid, n = c.params["id"], None
        if "budget_excluded" in c.body and not isinstance(c.body["budget_excluded"], bool):
            raise ApiError(400, "budget_excluded must be true or false")
        if "category_id" in c.body:
            n = planning.set_category(c.db, scope, c.user_id, [tid], str(c.body["category_id"] or ""), source="user")
            if n and "piggy_bank_id" not in c.body:  # a new category decides its piggy bank again
                with transaction(c.db):
                    c.db.execute("UPDATE transactions SET piggy_bank_id = NULL, piggy_bank_sorted_by = NULL "
                                 "WHERE id = ?", (tid,))
        if "budget_excluded" in c.body:
            n = piggy_banks.set_excluded(c.db, scope, c.user_id, [tid], c.body["budget_excluded"])
        if "piggy_bank_id" in c.body:  # which piggy bank a purchase in a shared category came from
            try:
                sorted_id, name = piggy_banks.sort(c.db, scope, c.user_id, tid, str(c.body["piggy_bank_id"] or ""))
            except piggy_banks.PiggyBankError as e:
                raise ApiError(404 if str(e) == "purchase not found" else 400, str(e)) from None
            if name is not None:  # cleared: back to its category's piggy bank; nothing to answer
                _answer_sort_questions(c, [tid, sorted_id], str(c.body["piggy_bank_id"]), name)
            else:
                anyio.from_thread.run_sync(svc.hub.publish, Audience(c.space_id), {"type": "budget"})
            n = 1
        if "splits" in c.body:  # split it across piggy banks ([] ends the split): splits.py
            try:
                splits.save(c.db, scope, c.user_id, tid, c.body["splits"])
            except piggy_banks.PiggyBankError as e:
                raise ApiError(404 if str(e) == "purchase not found" else 400, str(e)) from None
            anyio.from_thread.run_sync(svc.hub.publish, Audience(c.space_id), {"type": "budget"})
            n = 1
        if n is None:
            raise ApiError(400, "nothing to change")
        if n == 0:
            raise ApiError(404, "transaction not found")
        return {"ok": True}

    def _answer_sort_questions(c: Ctx, txn_ids: list[str], pig_id: str, pig_name: str) -> None:
        """Mark the space's "Which piggy bank?" entries for this purchase answered, and update
        everyone's open app (the entry and the piggy banks)."""
        who = get_user(c.db, c.user_id).display_name
        rows = c.db.execute("SELECT * FROM log_entries WHERE space_id = ? AND label = 'sort_purchase' "
                            "AND json_extract(payload_json, '$.sort.transaction_id') IN (SELECT value FROM json_each(?))",
                            (c.space_id, json.dumps(txn_ids))).fetchall()
        with transaction(c.db):
            for r in rows:
                payload = json.loads(r["payload_json"])
                payload["sort"]["answer"] = {"piggy_bank_id": pig_id, "name": pig_name, "by": who}
                c.db.execute("UPDATE log_entries SET payload_json = ? WHERE id = ?", (json.dumps(payload), r["id"]))
        for r in rows:
            row = c.db.execute("SELECT * FROM log_entries WHERE id = ?", (r["id"],)).fetchone()
            anyio.from_thread.run_sync(svc.hub.publish, Audience(c.space_id), {"type": "log", "entry": entry_view(row)})
        anyio.from_thread.run_sync(svc.hub.publish, Audience(c.space_id), {"type": "budget"})

    def _link_hints(body: dict[str, Any]) -> dict[str, Any]:
        """Link's onSuccess metadata (institution id, account names and masks) for the
        duplicate check. Optional and loosely validated: malformed hints are ignored."""
        inst = body.get("institution_id")
        raw = body.get("accounts")
        hints = [LinkedAccountHint(a["name"][:200], a["mask"][:8] if isinstance(a.get("mask"), str) else None)
                 for a in (raw if isinstance(raw, list) else [])[:50]
                 if isinstance(a, dict) and isinstance(a.get("name"), str)]
        return {"institution_id": inst[:64] if isinstance(inst, str) else None, "accounts": hints}

    def link_token(c: Ctx) -> dict[str, Any]:
        no_demo(c, "connect a real bank")
        consent(c)
        step_up(c)
        kind = c.body.get("kind", "banks")
        if kind not in LINK_KINDS:
            raise ValueError("kind must be banks or investments")
        return {"link_token": svc.provider.link_token(c.user_id, kind=kind, webhook_url=s.plaid_webhook_url,
                                                      redirect_uri=s.plaid_redirect_uri)}

    def exchange(c: Ctx) -> dict[str, Any]:
        no_demo(c, "connect a real bank")
        consent(c)
        public_token = c.body.get("public_token")
        if not isinstance(public_token, str) or not 0 < len(public_token) <= 256:
            raise ValueError("public_token is required")
        kind = c.body.get("kind", "banks")
        if kind not in LINK_KINDS:
            raise ValueError("kind must be banks or investments")
        cid = link_connection(c.db, svc.provider, svc.box, c.space_id, c.user_id, public_token,
                              kind=kind, **_link_hints(c.body))
        svc.worker.enqueue(cid, "link")
        return {"connection_id": cid}

    def reconnect(c: Ctx) -> dict[str, Any]:
        no_demo(c, "reconnect the demo's banks")
        row = _connection(c, linker_only=True)
        step_up(c)
        # Every reconnect also asks for whatever an older link lacks (card and loan details).
        token = svc.provider.link_token(c.user_id, access_token=svc.box.open(row["credential_enc"]),
                                        webhook_url=s.plaid_webhook_url, redirect_uri=s.plaid_redirect_uri,
                                        add_products=missing_products(row["products"]) or None)
        return {"link_token": token}

    def reconnected(c: Ctx) -> dict[str, Any]:
        no_demo(c, "reconnect the demo's banks")
        row = _connection(c, linker_only=True)
        # Link succeeded, so whatever reconnect asked consent for was given.
        products = json.dumps(json.loads(row["products"] or '["transactions"]') + missing_products(row["products"]))
        with transaction(c.db):
            c.db.execute("UPDATE connections SET status = 'ok', status_detail = NULL, "
                         "new_accounts_available = 0, products = ? WHERE id = ?", (products, row["id"]))
        svc.worker.enqueue(row["id"], "reconnect")
        return {"ok": True}

    def refresh_connection(c: Ctx) -> dict[str, Any]:
        """Check a bank now: sync it at once (what the bank already has comes in, and everything
        worked out from it, like recurring bills and early payments, is redone), and ask the bank
        to look for anything newer, which arrives by webhook as usual. Plaid bills each of those
        asks, so the bank is asked at most once an hour per bank and REFRESHES_PER_DAY per space;
        the sync always happens. ``asked``: whether the bank was asked this time. The ask is
        claimed in one write transaction before the bank is called, so requests at the same time
        can't each get one; an ask the bank refuses frees the hour but still counts for the day."""
        no_demo(c, "check the demo's banks for new transactions")
        row = _connection(c, linker_only=False)
        visible = {a["connection_id"] for a in queries.accounts(c.db, scope_for(c.db, Audience(c.space_id, c.user_id)))}
        if row["owner_user_id"] != c.user_id and row["id"] not in visible:
            raise ApiError(404, "connection not found")
        t = int(time.time())
        with transaction(c.db):  # claim the ask first: one writer at a time
            today = c.db.execute("SELECT count(*) FROM audit_events WHERE space_id = ? AND event = 'bank_refreshed' "
                                 "AND created_at > ?", (c.space_id, t - 86400)).fetchone()[0]
            before = c.db.execute("SELECT refreshed_at, refreshed_by FROM connections WHERE id = ?",
                                  (row["id"],)).fetchone()
            asked = today < REFRESHES_PER_DAY and c.db.execute(
                "UPDATE connections SET refreshed_at = ?, refreshed_by = ? WHERE id = ? "
                "AND (refreshed_at IS NULL OR refreshed_at <= ?)",
                (t, c.user_id, row["id"], t - REFRESH_COOLDOWN)).rowcount == 1
            if asked:
                audit(c.db, c.space_id, c.user_id, "bank_refreshed", connection_id=row["id"])
        if asked:
            try:
                svc.provider.refresh(svc.box.open(row["credential_enc"]))
            except ProviderError as e:
                with transaction(c.db):  # the hour is free again; the day's count stays
                    c.db.execute("UPDATE connections SET refreshed_at = ?, refreshed_by = ? WHERE id = ? "
                                 "AND refreshed_at = ? AND refreshed_by = ?",
                                 (before["refreshed_at"], before["refreshed_by"], row["id"], t, c.user_id))
                raise ApiError(502, str(e)) from None
        svc.worker.enqueue(row["id"], "refresh")
        return {"refreshed_at": t if asked else before["refreshed_at"], "asked": asked}

    def delete_connection(c: Ctx) -> dict[str, Any]:
        no_demo(c, "disconnect the demo's banks")
        row = _connection(c, linker_only=True)
        step_up(c)
        disconnect(c.db, svc.provider, svc.box, row["id"], c.user_id)
        return {"ok": True}

    def patch_account(c: Ctx) -> dict[str, Any]:
        aid = check_id(c.params.get("id"), "acct")
        row = c.db.execute("SELECT a.id, c.owner_user_id FROM accounts a JOIN connections c "
                           "ON c.id = a.connection_id WHERE a.id = ? AND a.space_id = ?",
                           (aid, c.space_id)).fetchone()
        if row is None:
            raise ApiError(404, "account not found")
        if row["owner_user_id"] != c.user_id:
            raise AccessError("only the person who linked this account can change it")
        if "visibility" in c.body:
            set_account_visibility(c.db, aid, c.user_id, str(c.body["visibility"]))
        for flag in ("include_in_budget", "hidden"):
            if flag in c.body:
                if not isinstance(c.body[flag], bool):
                    raise ValueError(f"{flag} must be true or false")
                with transaction(c.db):
                    c.db.execute(f"UPDATE accounts SET {flag} = ? WHERE id = ?", (int(c.body[flag]), aid))
        return {"ok": True}

    invite_emails: dict[str, list[float]] = {}  # inviter id or "to:" address -> when invites were emailed
    invite_emails_lock = threading.Lock()       # handlers run in worker threads

    def _invite_email_allowed(inviter_id: str, email: str) -> bool:
        """Count an invite email against the inviter's and the address's daily limits; False (and
        nothing counted) when either is used up."""
        t = time.monotonic()
        keys = ((inviter_id, INVITE_EMAILS_PER_DAY), ("to:" + email, INVITE_EMAILS_PER_ADDRESS_PER_DAY))
        with invite_emails_lock:
            for key, _ in keys:
                invite_emails[key] = [x for x in invite_emails.get(key, ()) if t - x < 86400]
                if not invite_emails[key]:
                    del invite_emails[key]
            if any(len(invite_emails.get(key, ())) >= limit for key, limit in keys):
                return False
            for key, _ in keys:
                invite_emails.setdefault(key, []).append(t)
            return True

    def create_invite(c: Ctx) -> dict[str, Any]:
        no_demo(c, "invite people")
        email = c.body.get("email")
        if not isinstance(email, str) or len(email) > 254:
            raise ValueError("email is required")
        step_up(c)
        if svc.mailer is not None and not _invite_email_allowed(c.user_id, email.strip().lower()):
            raise ApiError(429, "that's enough invites for today; try again tomorrow")
        iid = invite(c.db, c.space_id, c.user_id, email)
        return {"invite_id": iid, "emailed": _email_invite(c, iid)}

    def _email_invite(c: Ctx, iid: str) -> bool:
        if svc.mailer is None:
            return False
        row = c.db.execute("SELECT i.email, s.name AS space, u.display_name, u.email AS inviter_email "
                           "FROM invites i JOIN spaces s ON s.id = i.space_id JOIN users u ON u.id = i.invited_by "
                           "WHERE i.id = ?", (iid,)).fetchone()
        return svc.mailer.send_invite(invite_id=iid, to=row["email"], space=row["space"],
                                      inviter=row["display_name"] or row["inviter_email"],
                                      app_url=f"{s.public_base_url}/app/")

    # ------------------------------------------------------------- webhook --
    async def plaid_webhook(request: Request) -> Response:
        if svc.verifier is None:
            return _err(404, "not found")
        try:
            raw = await read_body(request, MAX_WEBHOOK_BODY)  # the exact bytes the signature covers
        except BodyTooLarge:
            return _err(413, "too large")
        token = request.headers.get("plaid-verification")

        def run() -> Response:
            try:
                body = svc.verifier.verify(raw, token)
            except WebhookRejected as e:
                log_event(logger, logging.WARNING, "plaid_webhook_rejected", reason=str(e))
                return _err(401, "unauthorized")
            db = db_open()
            try:
                outcome = handle(db, body)
            finally:
                db.close()
            if outcome.sync and outcome.connection_id:
                svc.worker.enqueue(outcome.connection_id, "webhook")
            return JSONResponse({"ok": True})

        return await anyio.to_thread.run_sync(run)

    # ---------------------------------------------------------------- auth --
    async def google_start(request: Request) -> Response:
        if not host_ok(request):
            return _err(400, "bad host")
        return svc.auth.start()

    async def google_callback(request: Request) -> Response:
        if not host_ok(request):
            return _err(400, "bad host")
        verifier = svc.auth.take_pending(request)
        if verifier is None:
            return svc.auth.fail("expired")
        code = request.query_params.get("code", "")
        if not code:
            return svc.auth.fail("cancelled")
        try:
            ident = await svc.auth.google_identity(code, verifier)
        except Exception as e:
            log_event(logger, logging.WARNING, "google_exchange_failed", exc=type(e).__name__)
            return svc.auth.fail("google")

        def run() -> Response:
            db = db_open()
            try:
                user_id = resolve_login(db, ident, s.allowed_emails, s.demo_mode)
                if user_id is None:
                    log_event(logger, logging.WARNING, "google_user_not_allowed", verified=ident.verified)
                    return svc.auth.fail("not_allowed")
                resp = RedirectResponse("/app/", status_code=302)
                svc.auth.open_session(db, user_id, resp)
                return resp
            finally:
                db.close()

        return await anyio.to_thread.run_sync(run)

    async def logout(request: Request) -> Response:
        if not host_ok(request) or not svc.auth.check_origin(request):
            return _err(403, "bad origin")
        try:
            raw = await read_body(request, MAX_BODY)
        except BodyTooLarge:
            return _err(413, "request too large")
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        endpoint = body.get("push_endpoint") if isinstance(body, dict) else None  # this device's, if subscribed

        def run() -> Response:
            db = db_open()
            try:
                resp = JSONResponse({"ok": True})
                svc.auth.logout(db, request, resp, endpoint if isinstance(endpoint, str) else None)
                return resp
            finally:
                db.close()

        return await anyio.to_thread.run_sync(run)

    async def app_page(request: Request) -> Response:
        index = WEB_DIST / "index.html"
        if not index.is_file():
            return Response("Frontend not built: run `bun run build` in web/.", status_code=503,
                            media_type="text/plain")
        # Read per request: `vite build --watch` rewrites it during development.
        html = index.read_text().replace("__PIGLET_ORIGIN__", s.public_base_url)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache", "Content-Security-Policy": CSP,
                                           "X-Content-Type-Options": "nosniff"})

    async def privacy_page(request: Request) -> Response:
        if not host_ok(request):
            return _err(400, "bad host")
        return HTMLResponse(privacy.page(s.privacy_contact), headers={
            "Cache-Control": "no-cache", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"})

    async def terms_page(request: Request) -> Response:
        if not host_ok(request):
            return _err(400, "bad host")
        return HTMLResponse(privacy.page(s.privacy_contact, privacy.TERMS), headers={
            "Cache-Control": "no-cache", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"})

    async def landing_page(request: Request) -> Response:
        """The public home page at / (what Google's consent-screen review looks at): what Piglet
        is, how data is handled, and links to the policy and terms."""
        if not host_ok(request):
            return _err(400, "bad host")
        if s.demo_mode == "open":
            action = ('<a class="btn btn-primary" href="/app/">Try the demo</a>'
                      '<a class="btn btn-quiet" href="/app/">Sign in</a>')
            note = "Sign in with Google to explore a sample household with made-up banks."
            if "*" not in s.allowed_emails:
                note += " Spaces for your real banks are by invitation for now."
        else:
            action = '<a class="btn btn-primary" href="/app/">Sign in</a>'
            note = "Piglet is by invitation for now. If someone invited you, sign in with the Google account they used."
        html_ = (privacy.page(s.privacy_contact, privacy.LANDING)
                 .replace("{{primary_action}}", action).replace("{{availability}}", note))
        return HTMLResponse(html_, headers={
            "Cache-Control": "no-cache", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"})

    async def healthz(request: Request) -> Response:
        return JSONResponse({"ok": True})

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        # A bank synced (new transactions, balances): everyone's open app in that space reloads its
        # numbers. Shared only: what reloads is fetched per person, so nothing private rides on it.
        loop = asyncio.get_running_loop()
        svc.worker.on_synced = lambda space_id: loop.call_soon_threadsafe(
            svc.hub.publish, Audience(space_id), {"type": "budget"})
        svc.worker.start()
        proactive = asyncio.create_task(svc.proactive.run()) if svc.proactive else None
        try:
            yield
        finally:
            if proactive is not None:
                proactive.cancel()
            await anyio.to_thread.run_sync(svc.worker.stop)

    a = lambda h: _api(h, mutating=False)  # noqa: E731
    m = lambda h: _api(h, mutating=True)  # noqa: E731
    S = "/app/api/spaces/{space}"

    routes = [
        Route("/", landing_page, methods=["GET", "HEAD"]),
        Route("/healthz", healthz, methods=["GET"]),
        Route("/plaid/webhook", plaid_webhook, methods=["POST"]),
        Route("/app", lambda r: RedirectResponse("/app/", status_code=308), methods=["GET"]),
        Route("/app/", app_page, methods=["GET", "HEAD"]),
        Route("/app/index.html", app_page, methods=["GET", "HEAD"]),
        Route("/app/privacy", privacy_page, methods=["GET", "HEAD"]),
        Route("/app/terms", terms_page, methods=["GET", "HEAD"]),
        Route("/app/oauth", app_page, methods=["GET", "HEAD"]),  # a bank's OAuth sign-in returns here
        Route("/app/auth/google/start", google_start, methods=["GET"]),
        Route("/app/auth/google/callback", google_callback, methods=["GET"]),
        Route("/app/auth/logout", logout, methods=["POST"]),
        Route("/app/api/me", _api(me, mutating=False, space=False), methods=["GET"]),
        Route("/app/api/spaces", _api(new_space, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/demo", _api(open_demo, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/passkeys", _api(passkey_status, mutating=False, space=False, lockable=False), methods=["GET"]),
        Route("/app/api/passkeys/register/options", _api(passkey_register_options, mutating=True, space=False, lockable=False),
              methods=["POST"]),
        Route("/app/api/passkeys/register", _api(passkey_register, mutating=True, space=False, lockable=False), methods=["POST"]),
        Route("/app/api/passkeys/auth/options", _api(passkey_auth_options, mutating=True, space=False, lockable=False),
              methods=["POST"]),
        Route("/app/api/passkeys/auth", _api(passkey_auth, mutating=True, space=False, lockable=False), methods=["POST"]),
        Route("/app/api/passkeys/{id}", _api(passkey_remove, mutating=True, space=False), methods=["DELETE"]),
        Route("/app/api/privacy/consent", _api(privacy_consent, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/account/deletion", _api(account_deletion, mutating=False, space=False), methods=["GET"]),
        Route("/app/api/account", _api(delete_account, mutating=True, space=False), methods=["DELETE"]),
        Route("/app/api/push/subscribe", _api(push_subscribe, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/push/unsubscribe", _api(push_unsubscribe, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/push/test", _api(push_test, mutating=True, space=False), methods=["POST"]),
        Route("/app/api/session/keepalive", _api(lambda c: {"ok": True}, mutating=True, space=False),
              methods=["POST"]),
        Route("/app/api/session/lock", _api(relock, mutating=True, space=False, lockable=False), methods=["POST"]),
        Route("/app/api/invites/{id}/accept", _api(answer_invite(True), mutating=True, space=False), methods=["POST"]),
        Route("/app/api/invites/{id}/decline", _api(answer_invite(False), mutating=True, space=False),
              methods=["POST"]),
        Route(S, a(space_detail), methods=["GET"]),
        Route(S, m(patch_space), methods=["PATCH"]),
        Route(S, m(delete_space), methods=["DELETE"]),
        Route(S + "/members/{id}/removal", a(removal_preview), methods=["GET"]),
        Route(S + "/members/{id}", m(remove_member), methods=["DELETE"]),
        Route(S + "/members/{id}", m(patch_member), methods=["PATCH"]),
        Route(S + "/invites", m(create_invite), methods=["POST"]),
        Route(S + "/invites/{id}", m(revoke), methods=["DELETE"]),
        Route(S + "/plaid/link-token", m(link_token), methods=["POST"]),
        Route(S + "/plaid/exchange", m(exchange), methods=["POST"]),
        Route(S + "/connections/{id}/reconnect", m(reconnect), methods=["POST"]),
        Route(S + "/connections/{id}/reconnected", m(reconnected), methods=["POST"]),
        Route(S + "/connections/{id}/refresh", m(refresh_connection), methods=["POST"]),
        Route(S + "/connections/{id}", m(delete_connection), methods=["DELETE"]),
        Route(S + "/accounts/{id}", m(patch_account), methods=["PATCH"]),
        Route(S + "/demo/reset", m(reset_demo), methods=["POST"]),
        Route(S + "/getting-started/dismiss", m(dismiss_getting_started_card), methods=["POST"]),
        Route(S + "/piggy-banks", a(piggy_bank_status), methods=["GET"]),
        Route(S + "/piggy-banks/to-sort", a(purchases_to_sort), methods=["GET"]),
        Route(S + "/recurring", a(list_recurring), methods=["GET"]),
        Route(S + "/forecast", a(get_forecast), methods=["GET"]),
        Route(S + "/recurring/{id}", m(patch_recurring), methods=["PATCH"]),
        Route(S + "/piggy-banks/recap", a(piggy_bank_recap), methods=["GET"]),
        Route(S + "/piggy-banks/order", m(piggy_bank_order), methods=["PUT"]),
        Route(S + "/piggy-banks/{id}", a(piggy_bank_detail), methods=["GET"]),
        Route(S + "/piggy-banks/{id}/set-aside", m(goal_set_aside), methods=["POST"]),
        Route(S + "/categories", a(list_categories), methods=["GET"]),
        Route(S + "/transactions/{id}", m(patch_transaction), methods=["PATCH"]),
        *build_chat_routes(svc, db_open, host_ok),
    ]
    if WEB_DIST.is_dir():
        routes.append(Mount("/app", app=_Static(directory=WEB_DIST)))
    return Starlette(routes=routes, lifespan=lifespan)


def make_services(s: Settings) -> Services:
    from .secrets import get_secret
    from .services import make_box, make_provider
    provider = make_provider(s)
    box = make_box(s)
    google_secret = "" if s.dev_no_auth_email else get_secret(
        s.google_client_secret_name, "GOOGLE_CLIENT_SECRET", s.gcp_project)
    fetch_key = getattr(provider, "webhook_verification_key", None)
    hub = Hub()
    push = _make_push(s)
    files = Store(files_dir(s.db_path), box)  # beside the database, sealed with the same key
    runner, classifier, demo_classifier = _make_agent(s, hub, push, files)
    messages = MessagePush(s.db_path, hub, push) if push is not None else None
    mailer = _make_mailer(s)
    return Services(
        settings=s, provider=provider, box=box, auth=WebAuth(s, google_secret),
        worker=SyncWorker(s.db_path, provider, box, poll_interval_hours=s.poll_interval_hours),
        verifier=PlaidWebhookVerifier(fetch_key, store=WebhookKeyStore(s.db_path)) if fetch_key else None,
        hub=hub, runner=runner, classifier=classifier, demo_classifier=demo_classifier, push=push, mailer=mailer, messages=messages,
        proactive=Proactive(s.db_path, hub, push=push, agent=runner.agent if runner else None)
        if s.proactive_enabled else None,
        passkeys=Passkeys(RelyingParty.for_url(s.public_base_url),
                          required=s.passkeys_required and not s.dev_no_auth_email),
        require_consent=True,
        files=files,
    )


def _make_push(s: Settings) -> WebPush | None:
    """Notifications need a VAPID key and subject; without them the app runs without push."""
    import os

    from .secrets import get_secret
    key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    if not key and s.vapid_private_key_secret_name:
        key = get_secret(s.vapid_private_key_secret_name, "VAPID_PRIVATE_KEY", s.gcp_project)
    if not key or not s.vapid_subject:
        log_event(logger, logging.WARNING, "push_disabled", reason="no VAPID key or subject")
        return None
    return WebPush(key, s.vapid_subject)


def _make_mailer(s: Settings) -> Mailer | None:
    """Invite emails need a Resend key and a sender; without them invites aren't emailed."""
    import os

    from .secrets import get_secret
    key = os.environ.get("RESEND_API_KEY", "").strip()
    if not key and s.resend_api_key_secret_name and s.invite_email_from:
        try:  # a missing or empty secret turns emails off rather than stopping the server
            key = get_secret(s.resend_api_key_secret_name, "RESEND_API_KEY", s.gcp_project)
        except RuntimeError as e:
            log_event(logger, logging.WARNING, "invite_email_disabled", reason=str(e))
            return None
    if not key or not s.invite_email_from:
        log_event(logger, logging.WARNING, "invite_email_disabled", reason="no Resend key or INVITE_EMAIL_FROM")
        return None
    return Mailer(key, s.invite_email_from, s.invite_template)


def _make_agent(s: Settings, hub: Hub, push: WebPush | None = None, files: Store | None = None
                ) -> tuple[ChatRunner | None, ClassifierBackend | None, ClassifierBackend | None]:
    """The agent needs an Anthropic API key; without one the rest of the server still runs.
    Demo spaces get their own model (DEMO_AGENT_MODEL) for turns and the reply classifier."""
    import os

    import anthropic

    from .agent import Agent, AnthropicBackend
    from .classifier import AnthropicClassifier
    from .secrets import get_secret
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key and s.anthropic_api_key_secret_name:
        key = get_secret(s.anthropic_api_key_secret_name, "ANTHROPIC_API_KEY", s.gcp_project)
    if not key:
        log_event(logger, logging.WARNING, "agent_disabled", reason="no ANTHROPIC_API_KEY")
        return None, None, None
    client = anthropic.AsyncAnthropic(api_key=key)
    agent = Agent(s.db_path, AnthropicBackend(client, s.agent_model, effort=s.agent_effort),
                  daily_token_budget=s.daily_token_budget,
                  demo_backend=AnthropicBackend(client, s.demo_agent_model, effort=s.agent_effort)
                  if s.demo_enabled else None, files=files)
    on_finished = MessagePush(s.db_path, hub, push).on_turn_finished if push is not None else None
    return (ChatRunner(agent, hub, on_finished=on_finished),  # Piglet's replies are pushed
            AnthropicClassifier(client, s.classifier_model, effort=s.classifier_effort),
            AnthropicClassifier(client, s.demo_agent_model, effort=s.classifier_effort) if s.demo_enabled else None)


def main() -> None:
    import uvicorn

    from .devenv import load_env_file
    from .logs import setup_logging

    load_env_file()
    import os
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    s = Settings.from_env()
    s.require_server()
    db = connect(s.db_path)
    migrate(db)
    db.close()
    app = build_app(make_services(s))
    log_event(logger, logging.INFO, "server_start", base_url=s.public_base_url, plaid_env=s.plaid_env,
              webhook=bool(s.plaid_webhook_url), dev_no_auth=bool(s.dev_no_auth_email))
    uvicorn.run(app, host=s.host, port=s.port, log_config=None, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
