"""Plaid webhooks: verify, then turn into connection status changes and sync requests.

Verification (Plaid's documented scheme, checked against their docs 2026-10-12):

1. ``Plaid-Verification`` is a JWT; its header must say ``alg: ES256`` and carry a ``kid``.
2. The ``kid`` selects a P-256 public key from ``/webhook_verification_key/get``, cached by
   ``kid`` and honoring ``expired_at``.
3. The signature must verify, ``iat`` must be at most 5 minutes old, and the payload's
   ``request_body_sha256`` must equal the SHA-256 of the raw body bytes (constant-time).

The endpoint is public, so forged requests must stay cheap: an unknown or failing ``kid``
triggers at most one key fetch per ``REFETCH_INTERVAL``, and at most ``MAX_FETCHES_PER_MINUTE``
fetches of kids Plaid hasn't given us before happen overall. Keys Plaid did give us are kept
(``WebhookKeyStore``, so a restart starts with them) and refetched outside that budget, so
requests with made-up kids can't stop the real key from being used. Nothing in a webhook is
trusted beyond "this Item has news"; the data itself is always pulled with the access token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from .db import connect, now, transaction
from .logs import log_event
from .sync import RECONNECT_SOON

logger = logging.getLogger(__name__)

MAX_AGE = 300
CLOCK_SKEW = 60
REFETCH_INTERVAL = 600
MAX_FETCHES_PER_MINUTE = 10   # of kids Plaid hasn't given us a key for before
MAX_CACHED_KIDS = 1000        # remembered failed kids before the oldest are forgotten
MAX_JWT_LEN = 4096

REAUTH_ERROR_CODES = {"ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "ACCESS_NOT_GRANTED",
                      "INVALID_UPDATED_USERNAME", "USER_PERMISSION_REVOKED"}


class WebhookRejected(Exception):
    """Verification failed. The reason is for logs only; the caller just gets a 401."""


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _public_key(jwk: dict[str, Any]) -> ec.EllipticCurvePublicKey:
    if (jwk.get("kty"), jwk.get("crv"), jwk.get("alg")) != ("EC", "P-256", "ES256"):
        raise WebhookRejected("unexpected key type")
    x = int.from_bytes(_b64url(jwk["x"]), "big")
    y = int.from_bytes(_b64url(jwk["y"]), "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


@dataclass
class _CachedKey:
    key: ec.EllipticCurvePublicKey | None  # None = the fetch failed (negative cache)
    expired_at: int | None
    fetched_at: float


class KeyStore(Protocol):
    def load(self) -> list[tuple[str, dict[str, Any], int]]: ...
    def save(self, kid: str, jwk: dict[str, Any], fetched_at: int) -> None: ...


class WebhookKeyStore:
    """Keys Plaid gave us, in the database (``webhook_keys``): public keys, nothing secret."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = db_path

    def load(self) -> list[tuple[str, dict[str, Any], int]]:
        db = connect(self._db_path)
        try:
            return [(r["kid"], json.loads(r["jwk_json"]), r["fetched_at"])
                    for r in db.execute("SELECT kid, jwk_json, fetched_at FROM webhook_keys")]
        finally:
            db.close()

    def save(self, kid: str, jwk: dict[str, Any], fetched_at: int) -> None:
        expired_at = jwk.get("expired_at")
        db = connect(self._db_path)
        try:
            with transaction(db):
                db.execute("INSERT INTO webhook_keys (kid, jwk_json, expired_at, fetched_at) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT (kid) DO UPDATE SET jwk_json = excluded.jwk_json, "
                           "expired_at = excluded.expired_at, fetched_at = excluded.fetched_at",
                           (kid, json.dumps(jwk), expired_at if isinstance(expired_at, int) else None, fetched_at))
        finally:
            db.close()


class PlaidWebhookVerifier:
    def __init__(self, fetch_key: Callable[[str], dict[str, Any]], *,
                 clock: Callable[[], float] = time.time, store: KeyStore | None = None) -> None:
        self._fetch = fetch_key
        self._clock = clock
        self._store = store
        self._loaded = store is None
        self._lock = threading.Lock()
        self._keys: dict[str, _CachedKey] = {}
        self._known: set[str] = set()  # kids Plaid has given us a key for
        self._fetch_times: list[float] = []

    def _load(self) -> None:
        """Once, under the lock: start with the keys Plaid gave us before."""
        self._loaded = True
        try:
            rows = self._store.load() if self._store else []
        except Exception as e:  # the keys are fetched again as needed
            log_event(logger, logging.WARNING, "webhook_keys_load_failed", exc=type(e).__name__)
            return
        for kid, jwk, fetched_at in rows:
            try:
                key = _public_key(jwk)
            except (WebhookRejected, KeyError, ValueError, TypeError):
                continue
            expired_at = jwk.get("expired_at")
            self._keys[kid] = _CachedKey(key, expired_at if isinstance(expired_at, int) else None, fetched_at)
            self._known.add(kid)

    def verify(self, raw_body: bytes, token: str | None) -> dict[str, Any]:
        """Return the parsed body if the webhook is authentic, else raise WebhookRejected."""
        if not token or len(token) > MAX_JWT_LEN or token.count(".") != 2:
            raise WebhookRejected("missing or malformed JWT")
        h64, p64, s64 = token.split(".")
        try:
            header = json.loads(_b64url(h64))
            payload = json.loads(_b64url(p64))
            sig = _b64url(s64)
        except (ValueError, TypeError):
            raise WebhookRejected("undecodable JWT") from None
        if not isinstance(header, dict) or header.get("alg") != "ES256":
            raise WebhookRejected("alg must be ES256")
        kid = header.get("kid")
        if not isinstance(kid, str) or not 0 < len(kid) <= 128:
            raise WebhookRejected("missing kid")
        if len(sig) != 64:
            raise WebhookRejected("bad signature length")
        der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        signed = f"{h64}.{p64}".encode("ascii")

        key = self._key(kid, refresh=False)
        if not self._sig_ok(key, der, signed):
            # Possibly a rotated key: refetch once (rate-limited), then give up.
            key = self._key(kid, refresh=True)
            if not self._sig_ok(key, der, signed):
                raise WebhookRejected("bad signature")

        if not isinstance(payload, dict):
            raise WebhookRejected("bad payload")
        iat = payload.get("iat")
        t = self._clock()
        if not isinstance(iat, int) or t - iat > MAX_AGE or iat - t > CLOCK_SKEW:
            raise WebhookRejected("stale or future iat")
        claimed = payload.get("request_body_sha256")
        actual = hashlib.sha256(raw_body).hexdigest()
        if not isinstance(claimed, str) or not hmac.compare_digest(claimed, actual):
            raise WebhookRejected("body hash mismatch")
        try:
            body = json.loads(raw_body)
        except ValueError:
            raise WebhookRejected("body is not JSON") from None
        if not isinstance(body, dict):
            raise WebhookRejected("body is not an object")
        return body

    @staticmethod
    def _sig_ok(key: ec.EllipticCurvePublicKey | None, der: bytes, signed: bytes) -> bool:
        if key is None:
            return False
        try:
            key.verify(der, signed, ec.ECDSA(hashes.SHA256()))
            return True
        except InvalidSignature:
            return False

    def _key(self, kid: str, *, refresh: bool) -> ec.EllipticCurvePublicKey | None:
        t = self._clock()
        with self._lock:
            if not self._loaded:
                self._load()
            cached = self._keys.get(kid)
            fresh = cached is not None and (cached.expired_at is None or cached.expired_at > t)
            if fresh and not refresh:
                return cached.key
            if cached is not None and t - cached.fetched_at < REFETCH_INTERVAL:
                return cached.key if fresh else None
            if kid not in self._known:  # a kid Plaid never gave us: these share one budget
                self._fetch_times = [f for f in self._fetch_times if t - f < 60]
                if len(self._fetch_times) >= MAX_FETCHES_PER_MINUTE:
                    log_event(logger, logging.WARNING, "webhook_key_fetch_throttled")
                    return cached.key if fresh else None
                self._fetch_times.append(t)
        jwk: dict[str, Any] | None = None
        try:
            jwk = self._fetch(kid)
            key, expired_at = _public_key(jwk), jwk.get("expired_at")
        except Exception as e:  # unknown kid, Plaid down, malformed key: all reject
            log_event(logger, logging.WARNING, "webhook_key_fetch_failed", exc=type(e).__name__)
            key, expired_at, jwk = None, None, None
        expired_at = expired_at if isinstance(expired_at, int) else None
        with self._lock:
            if key is None and kid not in self._known and len(self._keys) >= MAX_CACHED_KIDS:
                self._keys = {k: v for k, v in self._keys.items() if k in self._known}  # forget failed kids
            self._keys[kid] = _CachedKey(key, expired_at, t)
            if key is not None:
                self._known.add(kid)
        if key is not None and jwk is not None and self._store is not None:
            try:
                self._store.save(kid, {k: jwk[k] for k in ("alg", "kty", "crv", "x", "y", "expired_at") if k in jwk},
                                 int(t))
            except Exception as e:  # kept in memory anyway
                log_event(logger, logging.WARNING, "webhook_key_save_failed", exc=type(e).__name__)
        return key if expired_at is None or expired_at > t else None


# ----------------------------------------------------------------- handling --

@dataclass(frozen=True)
class WebhookOutcome:
    action: str
    connection_id: str | None = None
    sync: bool = False


# SYNC_UPDATES_AVAILABLE is the /transactions/sync signal, but Plaid also sends the legacy codes,
# sometimes without it (seen in sandbox right after Link). Any of them means "pull again"; the
# worker dedupes queued syncs, so the overlap costs nothing.
TRANSACTION_NEWS = frozenset({"SYNC_UPDATES_AVAILABLE", "INITIAL_UPDATE", "HISTORICAL_UPDATE", "DEFAULT_UPDATE"})


def handle(db: sqlite3.Connection, body: dict[str, Any]) -> WebhookOutcome:
    """Apply a verified webhook. Returns what happened and whether to queue a sync."""
    wtype = str(body.get("webhook_type", ""))[:64]
    code = str(body.get("webhook_code", ""))[:64]
    item_id = body.get("item_id") if isinstance(body.get("item_id"), str) else None
    conn = db.execute("SELECT id, status FROM connections WHERE provider = 'plaid' AND provider_item_id = ?",
                      (item_id,)).fetchone() if item_id else None
    cid = conn["id"] if conn else None

    if conn is None:
        outcome = WebhookOutcome("unknown_item")
    elif conn["status"] == "disconnected":
        outcome = WebhookOutcome("ignored_disconnected", cid)
    elif wtype == "TRANSACTIONS" and code in TRANSACTION_NEWS:
        outcome = WebhookOutcome("sync_queued", cid, sync=True)
    elif wtype in ("HOLDINGS", "LIABILITIES") and code == "DEFAULT_UPDATE":  # new prices, positions or terms
        outcome = WebhookOutcome("sync_queued", cid, sync=True)
    elif wtype == "ITEM":
        outcome = _item_webhook(db, cid, code, body)
    else:
        outcome = WebhookOutcome("ignored", cid)

    with transaction(db):
        db.execute("INSERT INTO webhook_events (received_at, webhook_type, webhook_code, item_id, "
                   "connection_id, action) VALUES (?, ?, ?, ?, ?, ?)",
                   (now(), wtype, code, item_id, outcome.connection_id, outcome.action))
    log_event(logger, logging.INFO, "plaid_webhook", webhook_type=wtype, webhook_code=code,
              connection_id=cid, action=outcome.action)
    return outcome


def _set_status(db: sqlite3.Connection, cid: str, status: str, detail: str | None) -> None:
    with transaction(db):
        db.execute("UPDATE connections SET status = ?, status_detail = ? WHERE id = ?", (status, detail, cid))


def _detail(db: sqlite3.Connection, cid: str) -> str | None:
    row = db.execute("SELECT status_detail FROM connections WHERE id = ?", (cid,)).fetchone()
    return row[0] if row else None


def _item_webhook(db: sqlite3.Connection, cid: str, code: str, body: dict[str, Any]) -> WebhookOutcome:
    if code == "ERROR":
        err = body.get("error") if isinstance(body.get("error"), dict) else {}
        display = err.get("display_message") if isinstance(err.get("display_message"), str) else None
        if err.get("error_code") in REAUTH_ERROR_CODES:
            _set_status(db, cid, "reauth_required", (display or "Your bank needs you to sign in again.")[:300])
            return WebhookOutcome("status:reauth_required", cid)
        if _detail(db, cid) == RECONNECT_SOON:  # still working until it's reconnected: keep the warning
            return WebhookOutcome("status:reauth_required", cid)
        _set_status(db, cid, "error", (display or "The bank connection reported an error.")[:300])
        return WebhookOutcome("status:error", cid)
    if code in ("PENDING_EXPIRATION", "PENDING_DISCONNECT"):
        _set_status(db, cid, "reauth_required", RECONNECT_SOON)
        return WebhookOutcome("status:reauth_required", cid)
    if code in ("USER_PERMISSION_REVOKED", "USER_ACCOUNT_REVOKED"):
        _set_status(db, cid, "error", "Access was revoked at the bank. Reconnect to resume syncing.")
        return WebhookOutcome("status:error", cid)
    if code == "LOGIN_REPAIRED":
        _set_status(db, cid, "ok", None)
        return WebhookOutcome("status:ok", cid, sync=True)
    if code == "NEW_ACCOUNTS_AVAILABLE":
        with transaction(db):
            db.execute("UPDATE connections SET new_accounts_available = 1 WHERE id = ?", (cid,))
        return WebhookOutcome("new_accounts_available", cid)
    return WebhookOutcome("ignored", cid)
