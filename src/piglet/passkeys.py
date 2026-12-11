"""Passkeys: phishing-resistant multi-factor step-up before sensitive actions.

Google sign-in proves who someone is but can't prove a second factor, so Piglet adds its
own: a WebAuthn passkey (Face ID / Touch ID, or a security key) with user verification
required. Sensitive actions (opening Plaid Link, disconnecting a bank, invites, role
changes, removing someone, deleting a space, removing a passkey) need a passkey check in
the last ``STEP_UP_SECONDS`` *in this session*; ``require_step_up`` raises
``StepUpRequired`` otherwise, and the app asks for Face ID and retries.

* **Challenges** are random, single-use, expire after ``CHALLENGE_TTL`` and are bound to the
  session that asked for them (stored on its ``web_sessions`` row).
* **Registration**: the first passkey needs only the Google session. Adding another needs a
  passkey check or a fresh Google sign-in (``FRESH_SIGNIN_SECONDS``), which is also how
  someone who lost their passkey recovers: sign out, sign in again, register a new one.
  Removing your last passkey signs out your other sessions, so none of them can set up a
  first one in its place.
* **App lock**: every data request needs the session to be unlocked (``require_unlocked``).
  A passkey check unlocks it for ``LOCK_SECONDS``, and each request while it's unlocked moves
  that on (the app pings while it's on screen). Opening the app fresh locks the session first
  (``relock``), and coming back after a minute in the background finds it locked, so both ask
  for Face ID again. Someone with no passkey sets one up to
  get in; someone who lost theirs signs in with Google again and adds a new one (above).
  Unlocking counts as a step-up check, and step-up keeps its own, longer window.
* **Who it applies to** (``applies``): the lock and step-up are for people in at least one
  standard (real) space. Someone whose only spaces are demos (made-up data), or who has none
  yet, is never asked for a passkey. The moment they create or join a real space it applies to
  the whole session, in every space, demo included (it's per session, not per space).
* **Verification** is py_webauthn's: origin, RP id, challenge, signature, user verification,
  and the signature counter (a counter that goes backwards is refused).
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from webauthn import (
    generate_authentication_options, generate_registration_options, verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, CredentialDeviceType, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .db import transaction

STEP_UP_SECONDS = 300
LOCK_SECONDS = 60
CHALLENGE_TTL = 300
FRESH_SIGNIN_SECONDS = 600
MAX_PASSKEYS = 10
NAME_MAX = 60


class StepUpRequired(Exception):
    """This action needs a recent passkey check. ``has_passkey`` tells the app whether to
    ask for Face ID or to set a passkey up first."""

    def __init__(self, has_passkey: bool) -> None:
        super().__init__("Confirm it's you with your passkey to continue.")
        self.has_passkey = has_passkey


class Locked(Exception):
    """The app is locked for this session: unlock with a passkey (or set one up first)."""

    def __init__(self, has_passkey: bool) -> None:
        super().__init__("Piglet is locked. Unlock it with your passkey.")
        self.has_passkey = has_passkey


class PasskeyError(ValueError):
    """A ceremony failed in a way that's safe to show (expired, wrong passkey, …)."""


@dataclass(frozen=True)
class RelyingParty:
    rp_id: str
    origin: str
    name: str = "Piglet"

    @classmethod
    def for_url(cls, public_base_url: str) -> RelyingParty:
        u = urlparse(public_base_url)
        return cls(rp_id=u.hostname or "", origin=f"{u.scheme}://{u.netloc}")


class Passkeys:
    def __init__(self, rp: RelyingParty, *, required: bool = True, clock: Callable[[], float] = time.time) -> None:
        self.rp = rp
        self.required = required
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock())

    # ------------------------------------------------------------- state --
    def _session(self, db: sqlite3.Connection, session: str | None) -> sqlite3.Row:
        row = db.execute("SELECT * FROM web_sessions WHERE token_hash = ?", (session or "",)).fetchone()
        if row is None:
            raise PasskeyError("sign in again to use passkeys")
        return row

    def count(self, db: sqlite3.Connection, user_id: str) -> int:
        return db.execute("SELECT count(*) FROM passkeys WHERE user_id = ?", (user_id,)).fetchone()[0]

    def applies(self, db: sqlite3.Connection, user_id: str) -> bool:
        """Whether this person needs the lock and step-up: required here, and they're in a real
        (standard) space. Demos alone hold only made-up data."""
        return self.required and db.execute(
            "SELECT 1 FROM memberships m JOIN spaces s ON s.id = m.space_id "
            "WHERE m.user_id = ? AND s.kind = 'standard' LIMIT 1", (user_id,)).fetchone() is not None

    def stepped_up(self, db: sqlite3.Connection, session: str | None) -> bool:
        if not session:
            return False
        row = db.execute("SELECT stepped_up_at FROM web_sessions WHERE token_hash = ?", (session,)).fetchone()
        return bool(row and row["stepped_up_at"] and self._now() - row["stepped_up_at"] <= STEP_UP_SECONDS)

    def require_step_up(self, db: sqlite3.Connection, user_id: str, session: str | None, *,
                        always: bool = False) -> None:
        """``always``: even for someone only in demos (removing a passkey they have)."""
        if not self.required or self.stepped_up(db, session):
            return
        if not always and not self.applies(db, user_id):
            return
        raise StepUpRequired(self.count(db, user_id) > 0)

    def unlocked(self, db: sqlite3.Connection, session: str | None) -> bool:
        if not session:
            return False
        row = db.execute("SELECT unlocked_until FROM web_sessions WHERE token_hash = ?", (session,)).fetchone()
        return bool(row and row["unlocked_until"] and row["unlocked_until"] >= self._now())

    def relock(self, db: sqlite3.Connection, session: str | None) -> None:
        """The app was just opened fresh: lock this session, whatever time is left on it."""
        if self.required and session:
            with transaction(db):
                db.execute("UPDATE web_sessions SET unlocked_until = NULL WHERE token_hash = ?", (session,))

    def require_unlocked(self, db: sqlite3.Connection, user_id: str, session: str | None) -> None:
        """Every data request: refuse a locked session, and keep an unlocked one unlocked.
        Nothing to do for someone only in demos (``applies``)."""
        if not self.applies(db, user_id):
            return
        row = db.execute("SELECT unlocked_until FROM web_sessions WHERE token_hash = ?", (session or "",)).fetchone()
        t = self._now()
        if not row or not row["unlocked_until"] or row["unlocked_until"] < t:
            raise Locked(self.count(db, user_id) > 0)
        if row["unlocked_until"] < t + LOCK_SECONDS - 5:  # don't write on every request
            with transaction(db):
                db.execute("UPDATE web_sessions SET unlocked_until = ? WHERE token_hash = ?", (t + LOCK_SECONDS, session))

    def status(self, db: sqlite3.Connection, user_id: str, session: str | None) -> dict[str, Any]:
        rows = db.execute("SELECT id, name, backed_up, created_at, last_used_at FROM passkeys WHERE user_id = ? "
                          "ORDER BY created_at", (user_id,)).fetchall()
        return {"required": self.applies(db, user_id), "steppedUp": self.stepped_up(db, session),
                "passkeys": [{"id": r["id"], "name": r["name"], "synced": bool(r["backed_up"]),
                              "createdAt": r["created_at"], "lastUsedAt": r["last_used_at"]} for r in rows]}

    def _set_challenge(self, db: sqlite3.Connection, session: str, kind: str) -> bytes:
        challenge = secrets.token_bytes(32)
        with transaction(db):
            db.execute("UPDATE web_sessions SET challenge = ?, challenge_kind = ?, challenge_expires = ? "
                       "WHERE token_hash = ?", (bytes_to_base64url(challenge), kind, self._now() + CHALLENGE_TTL, session))
        return challenge

    def _take_challenge(self, db: sqlite3.Connection, session: str, kind: str) -> bytes:
        """Single use: cleared whether or not the ceremony then verifies."""
        row = self._session(db, session)
        with transaction(db):
            db.execute("UPDATE web_sessions SET challenge = NULL, challenge_kind = NULL, challenge_expires = NULL "
                       "WHERE token_hash = ?", (session,))
        if not row["challenge"] or row["challenge_kind"] != kind or (row["challenge_expires"] or 0) < self._now():
            raise PasskeyError("that took too long; try again")
        return base64url_to_bytes(row["challenge"])

    def _mark_stepped_up(self, db: sqlite3.Connection, session: str) -> None:
        """A passkey check: counts for step-up, and unlocks the app."""
        t = self._now()
        db.execute("UPDATE web_sessions SET stepped_up_at = ?, unlocked_until = ? WHERE token_hash = ?",
                   (t, t + LOCK_SECONDS, session))

    # ------------------------------------------------------ registration --
    def registration_options(self, db: sqlite3.Connection, user_id: str, session: str | None) -> dict[str, Any]:
        row = self._session(db, session)
        existing = db.execute("SELECT id FROM passkeys WHERE user_id = ?", (user_id,)).fetchall()
        if len(existing) >= MAX_PASSKEYS:
            raise PasskeyError(f"you can have up to {MAX_PASSKEYS} passkeys; remove one first")
        if existing and not self.stepped_up(db, session) and self._now() - row["created_at"] > FRESH_SIGNIN_SECONDS:
            # Adding another passkey needs your passkey, or (to recover) a fresh Google sign-in.
            raise StepUpRequired(True)
        user = db.execute("SELECT email, display_name FROM users WHERE id = ?", (user_id,)).fetchone()
        opts = generate_registration_options(
            rp_id=self.rp.rp_id, rp_name=self.rp.name, user_id=user_id.encode(), user_name=user["email"],
            user_display_name=user["display_name"], challenge=self._set_challenge(db, row["token_hash"], "register"),
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"])) for r in existing])
        return json.loads(options_to_json(opts))

    def register(self, db: sqlite3.Connection, user_id: str, session: str | None, credential: Any,
                 name: str) -> dict[str, Any]:
        challenge = self._take_challenge(db, self._session(db, session)["token_hash"], "register")
        try:
            v = verify_registration_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=self.rp.rp_id,
                expected_origin=self.rp.origin, require_user_verification=True)
        except (WebAuthnException, ValueError, TypeError, KeyError) as e:
            raise PasskeyError("that passkey couldn't be verified") from e
        cid = bytes_to_base64url(v.credential_id)
        label = " ".join(str(name or "").split())[:NAME_MAX] or "Passkey"
        with transaction(db):
            if db.execute("SELECT 1 FROM passkeys WHERE id = ?", (cid,)).fetchone():
                raise PasskeyError("that passkey is already registered")
            db.execute("INSERT INTO passkeys (id, user_id, public_key, sign_count, name, backed_up, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (cid, user_id, v.credential_public_key, v.sign_count, label,
                        int(v.credential_device_type == CredentialDeviceType.MULTI_DEVICE), self._now()))
            self._mark_stepped_up(db, session or "")  # creating it required Face ID
        return {"id": cid, "name": label}

    # ---------------------------------------------------- authentication --
    def authentication_options(self, db: sqlite3.Connection, user_id: str, session: str | None) -> dict[str, Any]:
        row = self._session(db, session)
        creds = db.execute("SELECT id FROM passkeys WHERE user_id = ?", (user_id,)).fetchall()
        if not creds:
            raise StepUpRequired(False)
        opts = generate_authentication_options(
            rp_id=self.rp.rp_id, challenge=self._set_challenge(db, row["token_hash"], "authenticate"),
            allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"])) for r in creds],
            user_verification=UserVerificationRequirement.REQUIRED)
        return json.loads(options_to_json(opts))

    def authenticate(self, db: sqlite3.Connection, user_id: str, session: str | None, credential: Any) -> None:
        challenge = self._take_challenge(db, self._session(db, session)["token_hash"], "authenticate")
        cid = credential.get("id") if isinstance(credential, dict) else None
        key = db.execute("SELECT * FROM passkeys WHERE id = ? AND user_id = ?", (str(cid or ""), user_id)).fetchone()
        if key is None:
            raise PasskeyError("that passkey isn't registered to you")
        try:
            v = verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=self.rp.rp_id,
                expected_origin=self.rp.origin, credential_public_key=key["public_key"],
                credential_current_sign_count=key["sign_count"], require_user_verification=True)
        except (WebAuthnException, ValueError, TypeError, KeyError) as e:
            raise PasskeyError("that passkey couldn't be verified") from e
        with transaction(db):
            db.execute("UPDATE passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
                       (v.new_sign_count, self._now(), key["id"]))
            self._mark_stepped_up(db, session or "")

    # ----------------------------------------------------------- manage --
    def remove(self, db: sqlite3.Connection, user_id: str, session: str | None, passkey_id: str) -> None:
        """Needs a check, and ends every check this person has: a removed passkey (say, on a
        lost phone) mustn't leave any session confirmed. Removing the last one also signs out
        every other session: with no passkey left, a session could set up a first one (which
        needs only the session), so only this session and new Google sign-ins may."""
        self.require_step_up(db, user_id, session, always=True)
        with transaction(db):
            cur = db.execute("DELETE FROM passkeys WHERE id = ? AND user_id = ?", (passkey_id, user_id))
            if cur.rowcount != 1:
                raise PasskeyError("passkey not found")
            db.execute("UPDATE web_sessions SET stepped_up_at = NULL WHERE user_id = ?", (user_id,))
            # Other sessions (say, the lost phone's) lock too; this one stays open.
            db.execute("UPDATE web_sessions SET unlocked_until = NULL WHERE user_id = ? AND token_hash != ?",
                       (user_id, session or ""))
            if not db.execute("SELECT 1 FROM passkeys WHERE user_id = ? LIMIT 1", (user_id,)).fetchone():
                db.execute("DELETE FROM web_sessions WHERE user_id = ? AND token_hash != ?", (user_id, session or ""))
