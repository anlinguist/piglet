"""Passkey step-up, verified end to end with a software authenticator (real WebAuthn
attestation and assertions, checked by py_webauthn)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct

import anyio
import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from piglet.passkeys import LOCK_SECONDS, STEP_UP_SECONDS, Passkeys, RelyingParty

from .test_server import BASE, env  # noqa: F401  (fixture)


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Authenticator:
    """A platform authenticator in software: one P-256 key, user verification always on."""

    def __init__(self, rp_id: str, origin: str) -> None:
        self.rp_id, self.origin = rp_id, origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.count = 0

    def _client_data(self, kind: str, challenge: str, origin: str | None = None) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin,
                           "crossOrigin": False}).encode()

    def _auth_data(self, flags: int, extra: bytes = b"") -> bytes:
        self.count += 1
        return hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count) + extra

    def create(self, options: dict, *, origin: str | None = None) -> dict:
        nums = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        attested = bytes(16) + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose
        auth_data = self._auth_data(0x01 | 0x04 | 0x40, attested)  # UP, UV, AT
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        cd = self._client_data("webauthn.create", options["challenge"], origin)
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(att)}}

    def get(self, options: dict, *, uv: bool = True, origin: str | None = None) -> dict:
        auth_data = self._auth_data(0x01 | (0x04 if uv else 0))
        cd = self._client_data("webauthn.get", options["challenge"], origin)
        sig = self.key.sign(auth_data + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(auth_data),
                             "signature": b64u(sig), "userHandle": None}}


class Clock:
    def __init__(self) -> None:
        import time
        self.t = time.time()

    def __call__(self) -> float:
        return self.t


def with_passkeys(env):  # noqa: F811
    clock = Clock()
    env.svc.passkeys = Passkeys(RelyingParty.for_url(BASE), required=True, clock=clock)
    env.svc.auth._clock = clock
    return clock, Authenticator("piglet.test", BASE)


def session(env, user_id, flow):  # noqa: F811
    """Run ``flow(post, get, delete)`` with one signed-in client (one session)."""
    async def go():
        async with env.client_for(user_id) as c:
            async def post(path, body=None):
                return await c.post(path, content=json.dumps(body or {}), headers={"content-type": "application/json"})
            return await flow(post, c.get, c.delete)
    return anyio.run(go)


def test_link_needs_a_passkey_and_step_up_is_per_session(env):  # noqa: F811
    clock, authn = with_passkeys(env)
    link = f"/app/api/spaces/{env.sid}/plaid/link-token"

    async def first(post, get, delete):
        r = await post(link)  # the app is locked until there's a passkey
        assert (r.status_code, r.json()["code"], r.json()["hasPasskey"]) == (403, "locked", False)
        # Asking to authenticate with no passkey says to set one up instead.
        assert (await post("/app/api/passkeys/auth/options")).json()["hasPasskey"] is False
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        assert opts["rp"]["id"] == "piglet.test" and opts["authenticatorSelection"]["userVerification"] == "required"
        r = await post("/app/api/passkeys/register", {"credential": authn.create(opts), "name": "  iPhone  "})
        assert r.status_code == 200 and r.json()["passkey"]["name"] == "iPhone"
        assert (await post(link)).status_code == 200  # registering counted as a check
        clock.t += STEP_UP_SECONDS + 1
        assert (await post(link)).json()["hasPasskey"] is True  # expired
        opts = (await post("/app/api/passkeys/auth/options")).json()["options"]
        assert [c["id"] for c in opts["allowCredentials"]] == [b64u(authn.cred_id)]
        assert (await post("/app/api/passkeys/auth", {"credential": authn.get(opts)})).status_code == 200
        assert (await post(link)).status_code == 200
        status = (await get("/app/api/passkeys")).json()
        assert status["steppedUp"] is True and status["passkeys"][0]["lastUsedAt"]
    session(env, env.alex.id, first)

    # A different session (another browser, or a stolen cookie elsewhere) isn't stepped up.
    async def other(post, get, delete):
        assert (await post(link)).status_code == 403
    session(env, env.alex.id, other)


def test_bad_assertions_are_refused_and_challenges_are_single_use(env):  # noqa: F811
    clock, authn = with_passkeys(env)

    async def flow(post, get, delete):
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
        clock.t += STEP_UP_SECONDS + 1

        async def attempt(**kw):
            o = (await post("/app/api/passkeys/auth/options")).json()["options"]
            return await post("/app/api/passkeys/auth", {"credential": authn.get(o, **kw)})
        assert (await attempt(origin="https://evil.test")).status_code == 400  # phishing origin
        assert (await attempt(uv=False)).status_code == 400                   # no Face ID
        o = (await post("/app/api/passkeys/auth/options")).json()["options"]
        good = authn.get(o)
        assert (await post("/app/api/passkeys/auth", {"credential": good})).status_code == 200
        assert (await post("/app/api/passkeys/auth", {"credential": good})).status_code == 400  # replay
        # A challenge expires.
        o = (await post("/app/api/passkeys/auth/options")).json()["options"]
        clock.t += 301
        assert (await post("/app/api/passkeys/auth", {"credential": authn.get(o)})).status_code == 400
        # Someone else's passkey doesn't work for you.
        other = Authenticator("piglet.test", BASE)
        o = (await post("/app/api/passkeys/auth/options")).json()["options"]
        assert (await post("/app/api/passkeys/auth", {"credential": other.get(o)})).status_code == 400
    session(env, env.alex.id, flow)


def test_adding_and_removing_passkeys_needs_a_check_or_a_fresh_sign_in(env):  # noqa: F811
    clock, authn = with_passkeys(env)
    second = Authenticator("piglet.test", BASE)

    async def flow(post, get, delete):
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
        # Right after signing in, a second passkey can be added (that's also the recovery path).
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        assert [c["id"] for c in opts["excludeCredentials"]] == [b64u(authn.cred_id)]
        assert (await post("/app/api/passkeys/register", {"credential": second.create(opts)})).status_code == 200
        # Later in the same session, neither adding nor removing works without a check.
        clock.t += 3600
        assert (await post("/app/api/passkeys/register/options")).json()["code"] == "passkey_required"
        assert (await delete(f"/app/api/passkeys/{b64u(second.cred_id)}",
                             headers={"content-type": "application/json"})).status_code == 403
        o = (await post("/app/api/passkeys/auth/options")).json()["options"]
        await post("/app/api/passkeys/auth", {"credential": authn.get(o)})
        r = await delete(f"/app/api/passkeys/{b64u(second.cred_id)}", headers={"content-type": "application/json"})
        assert r.status_code == 200
        status = (await get("/app/api/passkeys")).json()
        assert [p["id"] for p in status["passkeys"]] == [b64u(authn.cred_id)]
        # Removing a passkey ends the confirmation: the next sensitive action asks again.
        assert status["steppedUp"] is False
        assert (await post(f"/app/api/spaces/{env.sid}/plaid/link-token")).json()["code"] == "passkey_required"
    session(env, env.alex.id, flow)


async def unlocked_but_not_stepped_up(post, clock, authn):
    """Register (which unlocks), then keep the app open past the step-up window."""
    opts = (await post("/app/api/passkeys/register/options")).json()["options"]
    await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
    for _ in range(STEP_UP_SECONDS // 50 + 1):
        clock.t += 50
        assert (await post("/app/api/session/keepalive")).status_code == 200


def test_the_app_locks_after_a_minute_away_and_a_passkey_unlocks_it(env):  # noqa: F811
    clock, authn = with_passkeys(env)
    S = f"/app/api/spaces/{env.sid}"

    async def flow(post, get, delete):
        # Fresh: locked, and the app learns whether to ask for Face ID or to set a passkey up.
        r = await get("/app/api/me")
        assert (r.status_code, r.json()["code"], r.json()["hasPasskey"]) == (403, "locked", False)
        assert (await get(f"{S}/log")).json()["code"] == "locked"  # conversation routes too
        assert (await get(f"{S}/attachments/att_01J00000000000000000000000")).json()["code"] == "locked"
        assert (await get("/app/api/passkeys")).status_code == 200  # the passkey routes stay open
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
        assert (await get("/app/api/me")).status_code == 200
        # While it's open (requests or the keepalive), it stays unlocked.
        for _ in range(3):
            clock.t += LOCK_SECONDS - 10
            assert (await post("/app/api/session/keepalive")).status_code == 200
        # A minute away locks it, for data and the keepalive alike.
        clock.t += LOCK_SECONDS + 1
        r = await get(f"{S}/piggy-banks")
        assert (r.status_code, r.json()["code"], r.json()["hasPasskey"]) == (403, "locked", True)
        assert (await post("/app/api/session/keepalive")).status_code == 403
        o = (await post("/app/api/passkeys/auth/options")).json()["options"]
        assert (await post("/app/api/passkeys/auth", {"credential": authn.get(o)})).status_code == 200
        assert (await get(f"{S}/log")).status_code == 200
        # Unlocking is a passkey check, so a sensitive action right after doesn't ask again.
        assert (await post(f"{S}/plaid/link-token")).status_code == 200
        # Opening the app fresh locks it straight away, even seconds after it was last used.
        assert (await post("/app/api/session/lock")).status_code == 200
        assert (await get("/app/api/me")).json()["code"] == "locked"
    session(env, env.alex.id, flow)

    # Another session (another browser, a copied cookie) is locked on its own.
    async def other(post, get, delete):
        assert (await get("/app/api/me")).json()["code"] == "locked"
    session(env, env.alex.id, other)


def test_sensitive_actions_all_need_step_up(env):  # noqa: F811
    clock, authn = with_passkeys(env)
    S = f"/app/api/spaces/{env.sid}"
    from piglet.spaces import accept_invites_for, create_user, invite
    sam = create_user(env.db, "sam@example.com", "Sam")
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    accept_invites_for(env.db, sam)

    async def flow(post, get, delete):
        await unlocked_but_not_stepped_up(post, clock, authn)
        h = {"content-type": "application/json"}
        checks = [
            await post(f"{S}/plaid/link-token"),
            await post(f"{S}/invites", {"email": "kid@example.com"}),
            await get(f"{S}/members/{sam.id}/removal"),  # a preview is fine (reads only)
        ]
        assert [r.status_code for r in checks] == [403, 403, 200]
        r = await delete(f"{S}/members/{sam.id}", headers=h)
        assert r.json()["code"] == "passkey_required"
        r = await delete(S, headers=h)
        assert r.json()["code"] == "passkey_required"
        # Reading and everyday edits don't ask.
        assert (await get(S)).status_code == 200
        assert (await post(f"{S}/threads", {"shared": True, "title": "hi"})).status_code == 200
    session(env, env.alex.id, flow)


def test_someone_only_in_demos_is_never_asked_for_a_passkey(env):  # noqa: F811
    """The lock and step-up are for people in a real space. A demo-only visitor goes straight in;
    the moment they join a real space, the whole session locks, the demo included."""
    clock, authn = with_passkeys(env)
    from piglet.spaces import create_user, invite
    vic = create_user(env.db, "vic@example.com", "Vic")

    async def flow(post, get, delete):
        h = {"content-type": "application/json"}
        assert (await post("/app/api/session/lock")).status_code == 200  # the app opening fresh
        me = await get("/app/api/me")
        assert me.status_code == 200 and me.json()["passkeys"]["required"] is False
        assert (await get("/app/api/passkeys")).json()["required"] is False
        demo_id = (await post("/app/api/demo", {"timezone": "UTC"})).json()["space_id"]
        D = f"/app/api/spaces/{demo_id}"
        assert (await get(D)).status_code == 200
        assert (await get(f"{D}/log")).status_code == 200  # conversation routes too
        assert (await post("/app/api/session/keepalive")).status_code == 200
        # No step-up for what would need one in a real space (here: deleting the demo, an account).
        demo_id = (await post(f"{D}/demo/reset")).json()["space_id"]
        D = f"/app/api/spaces/{demo_id}"
        assert (await get("/app/api/account/deletion")).status_code == 200

        # Joining a real space: from the next request on, everything is locked, the demo too.
        iid = invite(env.db, env.sid, env.alex.id, "vic@example.com")
        assert (await post(f"/app/api/invites/{iid}/accept")).status_code == 200
        for r in (await get("/app/api/me"), await get(D), await get(f"{D}/log"),
                  await get(f"/app/api/spaces/{env.sid}"), await post("/app/api/session/keepalive")):
            assert (r.status_code, r.json()["code"], r.json()["hasPasskey"]) == (403, "locked", False)
        assert (await delete(D, headers=h)).json()["code"] == "locked"
        assert (await post("/app/api/demo", {})).json()["code"] == "locked"
        # Setting up a passkey unlocks it; /me now says the lock applies.
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
        me = (await get("/app/api/me")).json()
        assert me["passkeys"] == {"required": True, "count": 1}
        # Step-up applies again too, in the real space and for the account, once the check is old.
        for _ in range(STEP_UP_SECONDS // 50 + 1):
            clock.t += 50
            assert (await post("/app/api/session/keepalive")).status_code == 200
        assert (await post(f"/app/api/spaces/{env.sid}/plaid/link-token")).json()["code"] == "passkey_required"
        assert (await delete("/app/api/account", headers=h)).json()["code"] == "passkey_required"
        # Opening the app fresh locks it again, for the demo as well.
        await post("/app/api/session/lock")
        assert (await get(D)).json()["code"] == "locked"
    session(env, vic.id, flow)


def test_a_member_of_a_real_space_is_locked_in_their_demo_too(env):  # noqa: F811
    clock, authn = with_passkeys(env)
    from piglet import demo
    from piglet.spaces import get_user
    sid, _ = demo.get_or_create(env.db, get_user(env.db, env.alex.id))
    D = f"/app/api/spaces/{sid}"

    async def flow(post, get, delete):
        assert (await get(D)).json()["code"] == "locked"
        assert (await post(f"{D}/demo/reset")).json()["code"] == "locked"
        await unlocked_but_not_stepped_up(post, clock, authn)
        # Unlocked: the demo works, and deleting it still needs no passkey check (made-up data),
        # while the same request on the real space does.
        assert (await get(D)).status_code == 200
        h = {"content-type": "application/json"}
        assert (await delete(f"/app/api/spaces/{env.sid}", headers=h)).json()["code"] == "passkey_required"
        assert (await delete(D, headers=h)).status_code == 200
        # With the demo gone, still in a real space: still locked after a minute away.
        clock.t += LOCK_SECONDS + 1
        assert (await get("/app/api/me")).json()["code"] == "locked"
    session(env, env.alex.id, flow)


def test_removing_a_passkey_always_needs_a_check(env):  # noqa: F811
    """Even for someone only in demos (they have a passkey from an earlier real space)."""
    clock, authn = with_passkeys(env)
    from piglet.spaces import create_user, invite
    vic = create_user(env.db, "vic@example.com", "Vic")
    iid = invite(env.db, env.sid, env.alex.id, "vic@example.com")

    async def flow(post, get, delete):
        assert (await post(f"/app/api/invites/{iid}/accept")).status_code == 200  # not locked yet
        opts = (await post("/app/api/passkeys/register/options")).json()["options"]
        await post("/app/api/passkeys/register", {"credential": authn.create(opts)})
        env.db.execute("DELETE FROM memberships WHERE user_id = ?", (vic.id,))
        env.db.commit()
        clock.t += STEP_UP_SECONDS + 1
        assert (await get("/app/api/me")).status_code == 200  # only demos (none): no lock
        r = await delete(f"/app/api/passkeys/{b64u(authn.cred_id)}", headers={"content-type": "application/json"})
        assert r.json()["code"] == "passkey_required"
    session(env, vic.id, flow)


def test_uploading_a_file_needs_the_app_unlocked(env):  # noqa: F811
    with_passkeys(env)

    async def go():
        async with env.client_for(env.alex.id) as c:
            r = await c.post(f"/app/api/spaces/{env.sid}/attachments?name=a.txt", content=b"hello",
                             headers={"content-type": "application/octet-stream"})
            return r.status_code, r.json().get("code")
    assert anyio.run(go) == (403, "locked")


def test_removing_the_last_passkey_signs_out_the_other_sessions(env):  # noqa: F811
    """With no passkey left, any session could set up a first one; so after the last one goes,
    only the session that removed it (and new Google sign-ins) can."""
    clock, authn = with_passkeys(env)
    fresh = Authenticator("piglet.test", BASE)
    second = Authenticator("piglet.test", BASE)

    async def go():
        async with env.client_for(env.alex.id) as mine, env.client_for(env.alex.id) as other:
            async def post(c, path, body=None):
                return await c.post(path, content=json.dumps(body or {}), headers={"content-type": "application/json"})
            opts = (await post(mine, "/app/api/passkeys/register/options")).json()["options"]
            await post(mine, "/app/api/passkeys/register", {"credential": authn.create(opts)})
            opts = (await post(mine, "/app/api/passkeys/register/options")).json()["options"]
            await post(mine, "/app/api/passkeys/register", {"credential": second.create(opts)})
            # Removing one of two leaves the other session signed in (locked, as before).
            r = await mine.delete(f"/app/api/passkeys/{b64u(second.cred_id)}", headers={"content-type": "application/json"})
            assert r.status_code == 200
            assert (await other.get("/app/api/passkeys")).status_code == 200
            o = (await post(mine, "/app/api/passkeys/auth/options")).json()["options"]
            await post(mine, "/app/api/passkeys/auth", {"credential": authn.get(o)})
            r = await mine.delete(f"/app/api/passkeys/{b64u(authn.cred_id)}", headers={"content-type": "application/json"})
            assert r.status_code == 200
            # The other session is gone: it can't set up a passkey of its own.
            assert (await other.get("/app/api/passkeys")).status_code == 401
            assert (await post(other, "/app/api/passkeys/register/options")).status_code == 401
            # The session that removed it carries on and can set up a new one.
            opts = (await post(mine, "/app/api/passkeys/register/options")).json()["options"]
            assert (await post(mine, "/app/api/passkeys/register",
                               {"credential": fresh.create(opts)})).status_code == 200
            assert (await mine.get("/app/api/me")).status_code == 200
    anyio.run(go)
