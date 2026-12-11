from __future__ import annotations

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from piglet.providers.base import SyncBatch
from piglet.webhooks import PlaidWebhookVerifier, WebhookRejected, handle

from .conftest import acct

NOW = 1_800_000_000


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Signer:
    def __init__(self, kid: str = "kid-1") -> None:
        self.kid = kid
        self.key = ec.generate_private_key(ec.SECP256R1())

    def jwk(self, **extra) -> dict:
        n = self.key.public_key().public_numbers()
        return {"alg": "ES256", "kty": "EC", "crv": "P-256", "kid": self.kid, "use": "sig",
                "x": b64(n.x.to_bytes(32, "big")), "y": b64(n.y.to_bytes(32, "big")),
                "created_at": NOW - 100, "expired_at": None, **extra}

    def sign(self, body: bytes, *, iat: int = NOW, alg: str = "ES256", body_hash: str | None = None,
             kid: str | None = None) -> str:
        header = b64(json.dumps({"alg": alg, "kid": kid or self.kid, "typ": "JWT"}).encode())
        payload = b64(json.dumps({"iat": iat, "request_body_sha256":
                                  body_hash or hashlib.sha256(body).hexdigest()}).encode())
        der = self.key.sign(f"{header}.{payload}".encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return f"{header}.{payload}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


@pytest.fixture
def signer():
    return Signer()


def verifier_for(*signers, clock=lambda: NOW):
    fetched = []
    keys = {s.kid: s.jwk() for s in signers}

    def fetch(kid):
        fetched.append(kid)
        if kid not in keys:
            raise RuntimeError("INVALID_WEBHOOK_VERIFICATION_KEY_ID")
        return keys[kid]

    v = PlaidWebhookVerifier(fetch, clock=clock)
    v.fetched = fetched
    v.keys = keys
    return v


BODY = b'{"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE", "item_id": "item-1"}'


def test_valid_webhook_verifies_and_key_is_cached(signer):
    v = verifier_for(signer)
    assert v.verify(BODY, signer.sign(BODY))["webhook_code"] == "SYNC_UPDATES_AVAILABLE"
    v.verify(BODY, signer.sign(BODY))
    assert v.fetched == ["kid-1"]


@pytest.mark.parametrize("mutate", [
    lambda s, b: (b + b" ", s.sign(b)),                               # body changed after signing
    lambda s, b: (b, s.sign(b, iat=NOW - 301)),                       # too old
    lambda s, b: (b, s.sign(b, iat=NOW + 120)),                       # from the future
    lambda s, b: (b, s.sign(b, alg="HS256")),                         # algorithm swap
    lambda s, b: (b, s.sign(b, body_hash="0" * 64)),                  # wrong hash claim
    lambda s, b: (b, Signer().sign(b)),                               # someone else's key, same kid
    lambda s, b: (b, None),
    lambda s, b: (b, "not.a.jwt.at.all"),
    lambda s, b: (b, s.sign(b)[:-4] + "AAAA"),                        # tampered signature
])
def test_forgeries_are_rejected(signer, mutate):
    v = verifier_for(signer)
    body, token = mutate(signer, BODY)
    with pytest.raises(WebhookRejected):
        v.verify(body, token)


def test_unknown_kids_cannot_make_us_hammer_plaid(signer):
    v = verifier_for(signer)
    attacker = Signer()
    for i in range(30):
        attacker.kid = f"forged-{i}"
        with pytest.raises(WebhookRejected):
            v.verify(BODY, attacker.sign(BODY))
    assert len(v.fetched) == 10  # MAX_FETCHES_PER_MINUTE
    # The same unknown kid repeatedly is fetched once (negative cache).
    v2 = verifier_for(signer)
    attacker.kid = "forged-x"
    for _ in range(5):
        with pytest.raises(WebhookRejected):
            v2.verify(BODY, attacker.sign(BODY))
    assert v2.fetched == ["forged-x"]


def test_rotated_key_is_refetched_after_interval(signer):
    t = [NOW]
    v = verifier_for(signer, clock=lambda: t[0])
    v.verify(BODY, signer.sign(BODY, iat=t[0]))
    rotated = Signer(kid="kid-1")             # Plaid replaced the key behind the same kid
    v.keys["kid-1"] = rotated.jwk()
    with pytest.raises(WebhookRejected):      # inside the refetch interval: no refetch yet
        v.verify(BODY, rotated.sign(BODY, iat=t[0]))
    t[0] += 601
    assert v.verify(BODY, rotated.sign(BODY, iat=t[0]))
    assert v.fetched == ["kid-1", "kid-1"]


def test_expired_key_is_not_used(signer):
    v = verifier_for(signer)
    v.keys["kid-1"] = signer.jwk(expired_at=NOW - 1)
    with pytest.raises(WebhookRejected):
        v.verify(BODY, signer.sign(BODY))


# ----------------------------------------------------------------- handling --

def _item(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")]))
    item_id = world.db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (conn,)).fetchone()[0]
    world.db.execute("UPDATE connections SET provider = 'plaid'")
    return conn, item_id


def status(world, conn):
    return world.db.execute("SELECT status, status_detail, new_accounts_available FROM connections WHERE id = ?",
                            (conn,)).fetchone()


def test_sync_updates_available_queues_sync(world):
    conn, item = _item(world)
    out = handle(world.db, {"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE", "item_id": item})
    assert (out.action, out.connection_id, out.sync) == ("sync_queued", conn, True)
    row = world.db.execute("SELECT webhook_type, webhook_code, action FROM webhook_events").fetchone()
    assert tuple(row) == ("TRANSACTIONS", "SYNC_UPDATES_AVAILABLE", "sync_queued")


def test_item_lifecycle(world):
    conn, item = _item(world)
    out = handle(world.db, {"webhook_type": "ITEM", "webhook_code": "ERROR", "item_id": item,
                            "error": {"error_code": "ITEM_LOGIN_REQUIRED", "display_message": None}})
    assert out.action == "status:reauth_required" and not out.sync
    assert status(world, conn)["status"] == "reauth_required"

    out = handle(world.db, {"webhook_type": "ITEM", "webhook_code": "LOGIN_REPAIRED", "item_id": item})
    assert out.sync and status(world, conn)["status"] == "ok"

    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "NEW_ACCOUNTS_AVAILABLE", "item_id": item})
    assert status(world, conn)["new_accounts_available"] == 1

    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "USER_PERMISSION_REVOKED", "item_id": item})
    assert status(world, conn)["status"] == "error"


def test_reconnect_soon_survives_syncs_until_reconnected(world):
    """PENDING_EXPIRATION comes once, and the Item keeps working until it expires: syncs carry
    on (the poll included), but only reconnecting or LOGIN_REPAIRED clears the warning."""
    from piglet.sync import RECONNECT_SOON
    from piglet.worker import SyncWorker
    conn, item = _item(world)
    token = list(world.provider.items)[-1]
    out = handle(world.db, {"webhook_type": "ITEM", "webhook_code": "PENDING_EXPIRATION", "item_id": item})
    assert out.action == "status:reauth_required"
    assert handle(world.db, {"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE",
                             "item_id": item}).sync
    assert world.sync(conn, token, SyncBatch(accounts=[acct("chk")])).status == "ok"
    assert tuple(status(world, conn))[:2] == ("reauth_required", RECONNECT_SOON)
    worker = SyncWorker(":memory:", world.provider, world.box, clock=lambda: 10**10)
    assert worker.queue_due_polls(world.db) == 1  # still working, so still polled

    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "LOGIN_REPAIRED", "item_id": item})
    assert tuple(status(world, conn))[:2] == ("ok", None)
    # A bank that needs signing in again now: a sync that works means it's fixed.
    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "ERROR", "item_id": item,
                      "error": {"error_code": "ITEM_LOGIN_REQUIRED", "display_message": None}})
    assert worker.queue_due_polls(world.db) == 0
    world.sync(conn, token, SyncBatch(accounts=[acct("chk")]))
    assert tuple(status(world, conn))[:2] == ("ok", None)


def test_reconnect_soon_survives_failed_syncs_and_error_webhooks(world):
    """A transient failure (or a non-sign-in ERROR webhook) while the warning is up keeps it, so
    the bank is still polled and the next good sync still shows "reconnect soon"."""
    from piglet.providers.base import ProviderError, ProviderUnavailable, ReauthRequired
    from piglet.sync import RECONNECT_SOON
    from piglet.worker import SyncWorker
    conn, item = _item(world)
    token = list(world.provider.items)[-1]
    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "PENDING_EXPIRATION", "item_id": item})
    worker = SyncWorker(":memory:", world.provider, world.box, clock=lambda: 10**10)
    for failure in (ProviderUnavailable("down"), ProviderError("odd")):
        world.provider.fail_with = failure
        world.sync(conn, token)
        assert tuple(status(world, conn))[:2] == ("reauth_required", RECONNECT_SOON)
        assert worker.queue_due_polls(world.db) == 1
    world.provider.fail_with = None
    handle(world.db, {"webhook_type": "ITEM", "webhook_code": "ERROR", "item_id": item,
                      "error": {"error_code": "INSTITUTION_DOWN", "display_message": "Down"}})
    assert tuple(status(world, conn))[:2] == ("reauth_required", RECONNECT_SOON)
    world.sync(conn, token, SyncBatch(accounts=[acct("chk")]))
    assert tuple(status(world, conn))[:2] == ("reauth_required", RECONNECT_SOON)
    # Signing in again *now* does replace it.
    world.provider.fail_with = ReauthRequired("Sign in again")
    world.sync(conn, token)
    assert tuple(status(world, conn))[:2] == ("reauth_required", "Sign in again")


def test_unknown_item_and_other_codes_are_recorded_but_ignored(world):
    conn, item = _item(world)
    assert handle(world.db, {"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE",
                             "item_id": "item-nope"}).action == "unknown_item"
    out = handle(world.db, {"webhook_type": "TRANSACTIONS", "webhook_code": "RECURRING_TRANSACTIONS_UPDATE", "item_id": item})
    assert (out.action, out.sync) == ("ignored", False)
    assert world.db.execute("SELECT count(*) FROM webhook_events").fetchone()[0] == 2


@pytest.mark.parametrize("code", ["HISTORICAL_UPDATE", "DEFAULT_UPDATE"])
def test_legacy_transaction_codes_queue_a_sync(world, code):
    _, item = _item(world)
    assert handle(world.db, {"webhook_type": "TRANSACTIONS", "webhook_code": code, "item_id": item}).sync


def test_made_up_kids_cant_keep_the_real_key_from_being_fetched(signer):
    """Kids Plaid never gave us share one fetch budget; a kid Plaid did give us is refetched
    outside it, and a fresh process starts with the keys it was given before."""
    t = [NOW]
    stored = {}

    class Store:
        def load(self):
            return [(kid, jwk, at) for kid, (jwk, at) in stored.items()]

        def save(self, kid, jwk, at):
            stored[kid] = (jwk, at)

    def make():
        v = verifier_for(signer, clock=lambda: t[0])
        v._store, v._loaded = Store(), False
        return v
    v = make()
    assert v.verify(BODY, signer.sign(BODY, iat=t[0]))
    assert list(stored) == [signer.kid]
    attacker = Signer()
    for i in range(30):
        attacker.kid = f"forged-{i}"
        with pytest.raises(WebhookRejected):
            v.verify(BODY, attacker.sign(BODY, iat=t[0]))
    assert len(v.fetched) == 10  # the budget, the real kid's first fetch included (it was new then)
    # Plaid rotates the key behind the same kid while made-up kids keep the budget used up.
    t[0] += 601
    attacker.kid = "forged-late"
    with pytest.raises(WebhookRejected):
        v.verify(BODY, attacker.sign(BODY, iat=t[0]))
    rotated = Signer(kid=signer.kid)
    v.keys[signer.kid] = rotated.jwk()
    assert v.verify(BODY, rotated.sign(BODY, iat=t[0]))
    # A restart starts with the stored key: no fetch needed, whatever else is going on.
    v2 = make()
    v2.keys[signer.kid] = rotated.jwk()
    for i in range(10):
        attacker.kid = f"forged-again-{i}"
        with pytest.raises(WebhookRejected):
            v2.verify(BODY, attacker.sign(BODY, iat=t[0]))
    assert v2.verify(BODY, rotated.sign(BODY, iat=t[0]))
    assert signer.kid not in v2.fetched


def test_failed_kids_are_forgotten_past_a_bound(signer, monkeypatch):
    from piglet import webhooks
    monkeypatch.setattr(webhooks, "MAX_CACHED_KIDS", 5)
    t = [NOW]
    v = verifier_for(signer, clock=lambda: t[0])
    v.verify(BODY, signer.sign(BODY, iat=t[0]))
    attacker = Signer()
    for i in range(40):
        t[0] += 7  # under the per-minute budget
        attacker.kid = f"forged-{i}"
        with pytest.raises(WebhookRejected):
            v.verify(BODY, attacker.sign(BODY, iat=t[0]))
    assert len(v._keys) <= 5 and signer.kid in v._keys


def test_webhook_key_store_round_trips(tmp_path, signer):
    from piglet.db import connect, migrate
    from piglet.webhooks import WebhookKeyStore
    path = tmp_path / "p.sqlite3"
    migrate(connect(path))
    store = WebhookKeyStore(path)
    store.save(signer.kid, signer.jwk(), NOW)
    store.save(signer.kid, signer.jwk(expired_at=NOW + 50), NOW + 1)
    [(kid, jwk, at)] = store.load()
    assert (kid, jwk["expired_at"], at) == (signer.kid, NOW + 50, NOW + 1)
