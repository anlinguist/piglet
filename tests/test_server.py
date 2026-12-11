"""The API through the real ASGI app (httpx2.ASGITransport).

The lifespan isn't run, so the sync worker thread never starts; tests drain its queue
with ``worker.run_pending()``.
"""

from __future__ import annotations

import json

import anyio
import httpx2
import pytest

from piglet.config import Settings
from piglet.crypto import CredentialBox, generate_key
from piglet.db import connect, migrate
from piglet.spaces import accept_invites_for, create_space, create_user, invite
from piglet.providers.base import SyncBatch
from piglet.providers.fake import FakeProvider
from piglet.server import Services, build_app
from piglet.webauth import GoogleIdentity, WebAuth, resolve_login
from piglet.worker import SyncWorker

from .conftest import acct, txn

BASE = "https://piglet.test"


@pytest.fixture
def env(tmp_path):
    s = Settings(data_dir=tmp_path, db_path=tmp_path / "p.sqlite3", gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="", plaid_webhook_url_override=None,
                 fake_plaid=True, public_base_url=BASE, google_client_id="gid")
    db = connect(s.db_path)
    migrate(db)
    alex = create_user(db, "alex@example.com", "Alex")
    sid = create_space(db, "Riveras", alex)
    provider, box = FakeProvider(), CredentialBox(generate_key())
    auth = WebAuth(s, "google-secret")
    svc = Services(s, provider, box, auth, SyncWorker(s.db_path, provider, box), verifier=None)
    app = build_app(svc)

    class Env:
        pass
    e = Env()
    e.s, e.db, e.alex, e.sid, e.svc, e.provider = s, db, alex, sid, svc, provider

    def client_for(user_id=None):
        cookies = {}
        if user_id:
            from starlette.responses import Response
            resp = Response()
            auth.open_session(db, user_id, resp)
            for header in resp.headers.getlist("set-cookie"):
                name, _, value = header.split(";")[0].partition("=")
                if name == auth.session_cookie:
                    cookies[name] = value
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, cookies=cookies,
                                  headers={"origin": BASE})
    e.client_for = client_for
    return e


def sp(env):
    return f"/app/api/spaces/{env.sid}"


def call(env, user_id, method, path, body=None, headers=None):
    async def go():
        async with env.client_for(user_id) as c:
            kw = {"headers": headers or {}}
            if body is not None:
                kw["content"] = json.dumps(body)
                kw["headers"] = {"content-type": "application/json", **kw["headers"]}
            return await c.request(method, path, **kw)
    return anyio.run(go)


def test_requires_session(env):
    assert call(env, None, "GET", "/app/api/me").status_code == 401


def test_me_and_link_flow(env):
    r = call(env, env.alex.id, "POST", sp(env) + "/plaid/link-token", {})
    assert r.status_code == 200 and r.json()["link_token"].startswith("link-fake-")
    assert env.provider.last_link["user_id"] == env.alex.id
    # Banks with their own sign-in page (OAuth) send people back to the app, which resumes Link.
    assert env.provider.last_link["redirect_uri"] == "https://piglet.test/app/oauth"

    r = call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "public-sandbox-1"})
    cid = r.json()["connection_id"]
    token = list(env.provider.items)[-1]
    env.provider.queue(token, SyncBatch(accounts=[acct("chk"), acct("card", type="credit")],
                                        added=[txn("chk", -500)]))
    assert env.svc.worker.run_pending() == 1

    me = call(env, env.alex.id, "GET", sp(env)).json()
    assert me["space"]["role"] == "owner"
    assert [c["id"] for c in me["connections"]] == [cid]
    assert sorted(a["name"] for a in me["accounts"]) == ["card", "chk"]
    assert all(a["mine"] and a["visibility"] == "shared" for a in me["accounts"])

    # Linking the same login again is refused before the exchange (no second Plaid Item).
    items = len(env.provider.items)
    hints = {"institution_id": "ins_fake", "accounts": [{"name": "chk", "mask": "chk"[-4:]}]}
    r = call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p2", **hints})
    assert r.status_code == 409 and "already connected in this space by" in r.json()["error"]
    assert len(env.provider.items) == items
    # Different accounts at the same institution (another login) still link.
    other = {"institution_id": "ins_fake", "accounts": [{"name": "Savings", "mask": "9999"}, {"bad": 1}]}
    assert call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p3", **other}).status_code == 200


def test_mutations_need_our_origin_and_json(env):
    for headers in ({"origin": "https://evil.test"}, {"content-type": "text/plain"}):
        r = call(env, env.alex.id, "POST", sp(env) + "/plaid/link-token", {}, headers=headers)
        assert r.status_code == 403
    async def wrong_host():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=build_app(env.svc)),
                                      base_url="https://other.test") as c:
            return await c.get("/app/api/me")
    assert anyio.run(wrong_host).status_code == 400


def test_member_permissions(env):
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    sam = create_user(env.db, "sam@example.com", "Sam")
    accept_invites_for(env.db, sam)
    cid = call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"}).json()["connection_id"]
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("chk")]))
    env.svc.worker.run_pending()
    acct_id = env.db.execute("SELECT id FROM accounts").fetchone()[0]

    # Sam sees the shared account but can't change it, reconnect it, or disconnect it.
    assert [a["id"] for a in call(env, sam.id, "GET", sp(env)).json()["accounts"]] == [acct_id]
    assert call(env, sam.id, "PATCH", f"{sp(env)}/accounts/{acct_id}", {"visibility": "private"}).status_code == 403
    assert call(env, sam.id, "POST", f"{sp(env)}/connections/{cid}/reconnect", {}).status_code == 403
    assert call(env, sam.id, "DELETE", f"{sp(env)}/connections/{cid}", {}).status_code == 403
    assert call(env, sam.id, "POST", sp(env) + "/invites", {"email": "x@example.com"}).status_code == 403

    # Alex makes it private: it disappears from Sam's view, connection included.
    assert call(env, env.alex.id, "PATCH", f"{sp(env)}/accounts/{acct_id}", {"visibility": "private"}).status_code == 200
    me = call(env, sam.id, "GET", sp(env)).json()
    assert me["accounts"] == [] and me["connections"] == []

    # Hidden accounts leave every view but stay listed for their linker.
    call(env, env.alex.id, "PATCH", f"{sp(env)}/accounts/{acct_id}", {"hidden": True})
    me = call(env, env.alex.id, "GET", sp(env)).json()
    assert me["accounts"] == [] and [a["id"] for a in me["hidden_accounts"]] == [acct_id]


def test_bad_ids(env):
    assert call(env, env.alex.id, "POST", sp(env) + "/connections/../etc/reconnect", {}).status_code in (400, 404, 405)
    assert call(env, env.alex.id, "POST", sp(env) + "/connections/acct_01M4S1MDC9HEACQNPB6Z703171/reconnect",
                {}).status_code == 400
    cid = call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"}).json()["connection_id"]
    assert call(env, env.alex.id, "POST", f"{sp(env)}/connections/{cid}/reconnect", {}).status_code == 200



def test_reconnect_adds_card_details(env):
    """A bank linked before card and loan details were asked for gets them by reconnecting: the
    same Item, asked consent for liabilities, and synced with them from then on."""
    cid = call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"}).json()["connection_id"]
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("card", type="credit")]))
    env.svc.worker.run_pending()
    env.db.execute("UPDATE connections SET products = '[\"transactions\"]' WHERE id = ?", (cid,))
    conn = lambda: call(env, env.alex.id, "GET", sp(env)).json()["connections"][0]
    assert conn()["card_details_missing"] is True

    assert call(env, env.alex.id, "POST", f"{sp(env)}/connections/{cid}/reconnect", {}).status_code == 200
    assert env.provider.last_link["add_products"] == ["liabilities"]
    assert env.provider.last_link["access_token"] is not None  # update mode on the same Item
    assert call(env, env.alex.id, "POST", f"{sp(env)}/connections/{cid}/reconnected", {}).status_code == 200
    products = env.db.execute("SELECT products FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    assert json.loads(products) == ["transactions", "liabilities"]
    assert conn()["card_details_missing"] is False

    # Linked with them already: reconnecting asks for nothing more.
    call(env, env.alex.id, "POST", f"{sp(env)}/connections/{cid}/reconnect", {})
    assert env.provider.last_link["add_products"] is None

# ------------------------------------------------------------------ sign-in --

def ident(email, sub="sub-1", verified=True):
    return GoogleIdentity(sub=sub, email=email, verified=verified, given_name="X", picture="https://evil.test/p.png")


def test_resolve_login(env):
    db = env.db
    # The owner created by the CLI binds their Google account on first sign-in.
    assert resolve_login(db, ident("Alex@Example.com", "g-alex")) == env.alex.id
    assert resolve_login(db, ident("alex@example.com", "g-alex")) == env.alex.id
    # Same email, different Google account: refused.
    assert resolve_login(db, ident("alex@example.com", "g-imposter")) is None
    # Unverified email or no invite: refused, and no user is created.
    assert resolve_login(db, ident("sam@example.com", "g-sam", verified=False)) is None
    assert resolve_login(db, ident("sam@example.com", "g-sam")) is None
    assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1
    # With an invite: the user is created but doesn't join until they accept in the app.
    invite(db, env.sid, env.alex.id, "sam@example.com")
    uid = resolve_login(db, ident("sam@example.com", "g-sam"))
    assert uid and db.execute("SELECT count(*) FROM memberships WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    assert db.execute("SELECT picture FROM user_profiles WHERE user_id = ?", (uid,)).fetchone()[0] == ""
    # On the operator allowlist: allowed with no invite; "*" allows anyone verified.
    assert resolve_login(db, ident("new@example.com", "g-new")) is None
    assert resolve_login(db, ident("new@example.com", "g-new"), frozenset({"new@example.com"}))
    assert resolve_login(db, ident("any@example.com", "g-any"), frozenset({"*"}))
    assert resolve_login(db, ident("any2@example.com", "g-any2", verified=False), frozenset({"*"})) is None


def test_google_callback_end_to_end(env):
    invite(env.db, env.sid, env.alex.id, "sam@example.com")

    def google(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/token":
            assert b"code_verifier=" in request.content
            return httpx2.Response(200, json={"access_token": "ya29.x"})
        return httpx2.Response(200, json={"sub": "g-sam", "email": "sam@example.com", "email_verified": True,
                                          "given_name": "Sam"})
    env.svc.auth._http = httpx2.AsyncClient(transport=httpx2.MockTransport(google))

    async def flow():
        async with env.client_for() as c:
            start = await c.get("/app/auth/google/start")
            assert start.status_code == 302
            state = httpx2.URL(start.headers["location"]).params["state"]
            done = await c.get(f"/app/auth/google/callback?state={state}&code=abc")
            assert done.status_code == 302 and done.headers["location"] == "/app/"
            me = await c.get("/app/api/me")
            # Replaying the same state fails.
            replay = await c.get(f"/app/auth/google/callback?state={state}&code=abc")
            return me, replay
    me, replay = anyio.run(flow)
    assert me.status_code == 200 and me.json()["user"]["given_name"] == "Sam"
    assert "auth_error=expired" in replay.headers["location"]


def test_piggy_bank_endpoint_and_me_fields(env):
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    cats = ids_by_key(env.db, env.sid)
    make_piggy_bank(env.db, env.sid, env.alex.id, "Eating out", 40_000, category_ids=[cats["dining"]])
    r = call(env, env.alex.id, "GET", sp(env) + "/piggy-banks?month=2026-10").json()
    assert r["month"] == "2026-10" and [(b["name"], b["available_minor"]) for b in r["piggy_banks"]] == \
        [("Eating out", 40_000)]
    assert call(env, env.alex.id, "GET", sp(env) + "/piggy-banks?month=Oct").status_code == 400
    pig = r["piggy_banks"][0]["id"]
    d = call(env, env.alex.id, "GET", sp(env) + f"/piggy-banks/{pig}?month=2026-10").json()
    assert d["piggy_bank"]["name"] == "Eating out" and d["purchases"] == [] and d["moves"] == []
    assert call(env, env.alex.id, "GET", sp(env) + "/piggy-banks/pig_nope?month=2026-10").status_code == 404
    me = call(env, env.alex.id, "GET", "/app/api/me").json()
    assert me["agent"] == {"available": False} and [x["id"] for x in me["spaces"]] == [env.sid]
    space = call(env, env.alex.id, "GET", sp(env)).json()
    assert space["members"][0]["picture"] == "" and space["members"][0]["role"] == "owner"


def test_app_page_has_strict_csp(env):
    r = call(env, None, "GET", "/app/")
    assert r.status_code in (200, 503)
    if r.status_code == 200:
        csp = r.headers["content-security-policy"]
        assert "script-src 'self' https://cdn.plaid.com/link/v2/stable/link-initialize.js;" in csp
        assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]


def test_push_and_alert_settings(env):
    me = call(env, env.alex.id, "GET", "/app/api/me").json()
    assert me["push"] == {"available": False, "public_key": None, "subscriptions": 0}
    assert call(env, env.alex.id, "POST", "/app/api/push/subscribe", {"endpoint": "x"}).status_code == 503
    assert call(env, env.alex.id, "PATCH", sp(env), {"large_txn_minor": 1000_00}).status_code == 200
    assert call(env, env.alex.id, "GET", sp(env)).json()["space"]["large_txn_minor"] == 1000_00
    assert call(env, env.alex.id, "PATCH", sp(env), {"large_txn_minor": 7}).status_code == 400

    from piglet.webpush import WebPush, generate_vapid_key
    env.svc.push = WebPush(generate_vapid_key(), "mailto:ops@example.com")
    me = call(env, env.alex.id, "GET", "/app/api/me").json()
    assert me["push"]["available"] and len(me["push"]["public_key"]) == 87
    bad = {"endpoint": "https://evil.test/x", "keys": {"p256dh": "a", "auth": "b"}}
    assert call(env, env.alex.id, "POST", "/app/api/push/subscribe", bad).status_code == 400


def test_plaid_redirect_uri_setting(env):
    from dataclasses import replace
    assert env.s.plaid_redirect_uri == "https://piglet.test/app/oauth"
    assert replace(env.s, plaid_redirect_uri_override="none").plaid_redirect_uri is None
    assert replace(env.s, plaid_redirect_uri_override="https://x.test/back").plaid_redirect_uri == "https://x.test/back"
    assert replace(env.s, public_base_url="http://localhost:8002").plaid_redirect_uri is None


def test_members_sort_purchases_they_can_see(env):
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    sam = create_user(env.db, "sam@example.com", "Sam")
    accept_invites_for(env.db, sam)
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"})
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("chk"), acct("card", type="credit")],
                                                                added=[txn("chk", -500), txn("card", -900)]))
    env.svc.worker.run_pending()
    card = env.db.execute("SELECT id FROM accounts WHERE provider_account_id = 'card'").fetchone()[0]
    call(env, env.alex.id, "PATCH", f"{sp(env)}/accounts/{card}", {"visibility": "private"})
    joint_txn, card_txn = (env.db.execute("SELECT t.id FROM transactions t JOIN accounts a ON a.id = t.account_id "
                                          "WHERE a.provider_account_id = ?", (k,)).fetchone()[0] for k in ("chk", "card"))
    cats = {c["name"]: c for c in call(env, sam.id, "GET", sp(env) + "/categories").json()["categories"]}
    groceries = cats["Groceries"]["id"]

    r = call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {"category_id": groceries, "budget_excluded": True})
    assert r.status_code == 200
    row = env.db.execute("SELECT category_id, category_source, budget_excluded FROM transactions WHERE id = ?",
                         (joint_txn,)).fetchone()
    assert tuple(row) == (groceries, "user", 1)
    # Alex's private card isn't in Sam's view: it doesn't exist for Sam.
    assert call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{card_txn}", {"category_id": groceries}).status_code == 404
    assert call(env, env.alex.id, "PATCH", f"{sp(env)}/transactions/{card_txn}", {"budget_excluded": True}).status_code == 200
    assert call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {"budget_excluded": "yes"}).status_code == 400
    assert call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {}).status_code == 400

    # Groceries now feeds two piggy banks: the purchase waits to be sorted, and sorting it answers
    # the space's "Which piggy bank?" entry.
    from piglet import conversation
    from piglet.scope import Audience
    from .conftest import make_piggy_bank
    family = make_piggy_bank(env.db, env.sid, env.alex.id, "Family", 50_000, category_ids=[groceries])
    mine = make_piggy_bank(env.db, env.sid, env.alex.id, "Sam's", 10_000, category_ids=[groceries])
    call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {"budget_excluded": False})
    cats = {c["name"]: c for c in call(env, sam.id, "GET", sp(env) + "/categories").json()["categories"]}
    assert [p["name"] for p in cats["Groceries"]["piggy_banks"]] == ["Family", "Sam's"]
    [p] = call(env, sam.id, "GET", sp(env) + "/piggy-banks/to-sort?month=2026-10").json()["purchases"]
    assert p["id"] == joint_txn and [o["id"] for o in p["options"]] == [family, mine]
    entry = conversation.add_log_entry(env.db, Audience(env.sid), kind="alert", label="sort_purchase",
                                       author_kind="system", text="Which piggy bank?",
                                       payload={"sort": {"transaction_id": joint_txn, "options": p["options"]}})
    assert call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {"piggy_bank_id": mine}).status_code == 200
    assert call(env, sam.id, "GET", sp(env) + "/piggy-banks/to-sort?month=2026-10").json()["purchases"] == []
    answer = json.loads(env.db.execute("SELECT payload_json FROM log_entries WHERE id = ?", (entry,)).fetchone()[0])
    assert answer["sort"]["answer"] == {"piggy_bank_id": mine, "name": "Sam's", "by": "Sam"}
    assert call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{card_txn}", {"piggy_bank_id": mine}).status_code == 404
    # Picking a category again lets the category decide: Groceries is shared, so it's back to sort.
    call(env, sam.id, "PATCH", f"{sp(env)}/transactions/{joint_txn}", {"category_id": groceries})
    assert [p["id"] for p in call(env, sam.id, "GET", sp(env) + "/piggy-banks/to-sort?month=2026-10").json()["purchases"]] == [joint_txn]


def test_checking_a_bank_now_always_syncs_and_asks_the_bank_once_an_hour(env):
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    sam = create_user(env.db, "sam@example.com", "Sam")
    accept_invites_for(env.db, sam)
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"})
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("chk")]))
    env.svc.worker.run_pending()
    conn = env.db.execute("SELECT id FROM connections").fetchone()[0]
    r = call(env, sam.id, "POST", f"{sp(env)}/connections/{conn}/refresh", {})  # Sam sees its shared account
    assert r.status_code == 200 and len(env.provider.refreshed) == 1
    assert env.svc.worker.run_pending() == 1  # and synced now, whatever the refresh turns up later
    # Within the hour: synced again, but the bank isn't asked (Plaid bills each ask).
    again = call(env, env.alex.id, "POST", f"{sp(env)}/connections/{conn}/refresh", {})
    assert again.status_code == 200 and again.json()["asked"] is False
    assert env.svc.worker.run_pending() == 1
    c = next(x for x in call(env, env.alex.id, "GET", sp(env)).json()["connections"] if x["id"] == conn)
    assert c["refreshed_by"] == "Sam" and c["refreshed_at"]
    assert len(env.provider.refreshed) == 1


def test_checking_a_bank_twice_at_once_asks_the_bank_once(env):
    """The ask is claimed before the bank is called: a second request while the first is still
    waiting on the bank gets a sync but no ask of its own."""
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"})
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("chk")]))
    env.svc.worker.run_pending()
    conn = env.db.execute("SELECT id FROM connections").fetchone()[0]
    inner, started = [], []
    real = env.provider.refresh
    second = env.client_for(env.alex.id)  # its session is made here, on the test's connection

    async def ask_again():
        async with second as c:
            return await c.post(f"{sp(env)}/connections/{conn}/refresh", content="{}",
                                headers={"content-type": "application/json"})

    def slow_refresh(token):
        if not started:  # another request arrives while the bank is being asked
            started.append(True)
            inner.append(anyio.run(ask_again))  # on this worker thread, which has no event loop
        return real(token)
    env.provider.refresh = slow_refresh
    r = call(env, env.alex.id, "POST", f"{sp(env)}/connections/{conn}/refresh", {})
    assert r.status_code == 200 and r.json()["asked"] is True
    assert inner[0].status_code == 200 and inner[0].json()["asked"] is False
    assert len(env.provider.refreshed) == 1


def test_a_refused_ask_frees_the_hour_but_counts_for_the_day(env):
    from piglet.providers.base import ProviderError
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "p"})
    env.provider.queue(list(env.provider.items)[-1], SyncBatch(accounts=[acct("chk")]))
    env.svc.worker.run_pending()
    conn = env.db.execute("SELECT id FROM connections").fetchone()[0]
    real = env.provider.refresh

    def refuse(token):
        raise ProviderError("the bank isn't answering")
    env.provider.refresh = refuse
    assert call(env, env.alex.id, "POST", f"{sp(env)}/connections/{conn}/refresh", {}).status_code == 502
    assert env.db.execute("SELECT refreshed_at FROM connections WHERE id = ?", (conn,)).fetchone()[0] is None
    env.provider.refresh = real
    r = call(env, env.alex.id, "POST", f"{sp(env)}/connections/{conn}/refresh", {})
    assert r.json()["asked"] is True
    assert env.db.execute("SELECT count(*) FROM audit_events WHERE event = 'bank_refreshed'").fetchone()[0] == 2


def _state_request(auth, query, sealed):
    from starlette.requests import Request
    headers = [(b"cookie", f"{auth.state_cookie}={sealed}".encode())] if sealed else []
    return Request({"type": "http", "query_string": query.encode(), "headers": headers})


def _started(auth):
    from urllib.parse import parse_qs, urlparse
    resp = auth.start()
    q = parse_qs(urlparse(resp.headers["location"]).query)
    sealed = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.state_cookie))
    return resp, q["state"][0], q["code_challenge"][0], sealed.split(";")[0].partition("=")[2]


def test_google_sign_in_state_lives_in_the_browser_not_a_shared_table(env):
    import base64
    import hashlib
    t = [1_000_000.0]
    auth = WebAuth(env.s, "google-secret", clock=lambda: t[0])
    # Anyone can start sign-in as often as they like without using up anyone else's.
    for _ in range(200):
        resp, *_ = _started(auth)
        assert resp.headers["location"].startswith("https://accounts.google.com/")
    resp, state, challenge, sealed = _started(auth)
    assert state not in sealed  # sealed, not just signed
    verifier = auth.take_pending(_state_request(auth, f"state={state}", sealed))
    assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode() == challenge
    # Another browser's cookie, no cookie, a tampered one, or a stale one: no.
    _, other_state, _, other_sealed = _started(auth)
    assert auth.take_pending(_state_request(auth, f"state={state}", other_sealed)) is None
    assert auth.take_pending(_state_request(auth, f"state={state}", "")) is None
    assert auth.take_pending(_state_request(auth, f"state={state}", sealed[:-4] + "AAAA")) is None
    assert auth.take_pending(_state_request(auth, "state=", sealed)) is None
    assert WebAuth(env.s, "google-secret", clock=lambda: t[0]).take_pending(
        _state_request(auth, f"state={state}", sealed)) is None  # another process's key
    t[0] += 601
    assert auth.take_pending(_state_request(auth, f"state={other_state}", other_sealed)) is None


def test_signing_in_again_relinks_the_device_to_the_new_session(env):
    """The app re-sends its existing subscription after signing in: the same endpoint moves to the
    new session, so the old session ending (expiry, sweep) no longer takes it."""
    from piglet import webpush
    from .test_proactive import _sub
    env.svc.push = webpush.WebPush(webpush.generate_vapid_key(), "mailto:ops@example.com")
    phone = _sub(n=1)
    hashes = lambda: [r[0] for r in env.db.execute("SELECT session_hash FROM push_subscriptions")]  # noqa: E731

    async def flow():
        json_ = {"content-type": "application/json"}
        async with env.client_for(env.alex.id) as a:
            assert (await a.post("/app/api/push/subscribe", content=json.dumps(phone), headers=json_)).status_code == 200
        [old] = hashes()
        async with env.client_for(env.alex.id) as b:
            assert (await b.post("/app/api/push/subscribe", content=json.dumps(phone), headers=json_)).status_code == 200
        [new] = hashes()
        return old, new
    old, new = anyio.run(flow)
    assert old and new and old != new
    env.db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (old,))
    env.db.commit()
    assert hashes() == [new]


def test_signing_out_stops_push_to_that_device(env):
    from piglet import retention, webpush
    from .test_proactive import _sub
    env.svc.push = webpush.WebPush(webpush.generate_vapid_key(), "mailto:ops@example.com")
    endpoints = lambda: {r[0] for r in env.db.execute("SELECT endpoint FROM push_subscriptions")}  # noqa: E731
    phone, laptop, ipad = (_sub(n=n) for n in (1, 2, 3))
    # Subscribed before subscriptions were tied to a session (no session_hash).
    webpush.subscribe(env.db, env.alex.id, webpush.parse_subscription(ipad))

    async def flow():
        async with env.client_for(env.alex.id) as a, env.client_for(env.alex.id) as b:
            json_ = {"content-type": "application/json"}
            assert (await a.post("/app/api/push/subscribe", content=json.dumps(phone), headers=json_)).status_code == 200
            assert (await b.post("/app/api/push/subscribe", content=json.dumps(laptop), headers=json_)).status_code == 200
            assert endpoints() == {phone["endpoint"], laptop["endpoint"], ipad["endpoint"]}
            # Signing out on the old iPad: its session's subscription goes, and the endpoint it sends.
            out = await a.post("/app/auth/logout", content=json.dumps({"push_endpoint": ipad["endpoint"]}),
                               headers=json_)
            assert out.status_code == 200
            assert endpoints() == {laptop["endpoint"]}
    anyio.run(flow)
    # Signing out can't take someone else's device with it.
    sam = create_user(env.db, "sam@example.com", "Sam")
    webpush.subscribe(env.db, sam.id, webpush.parse_subscription(_sub(n=9)))

    async def sam_out():
        async with env.client_for(env.alex.id) as a:
            await a.post("/app/auth/logout", content=json.dumps({"push_endpoint": _sub(n=9)["endpoint"]}),
                         headers={"content-type": "application/json"})
    anyio.run(sam_out)
    assert _sub(n=9)["endpoint"] in endpoints()
    # A session that has expired gets nothing, and once it's swept its subscription goes.
    seen = []
    wp = webpush.WebPush(webpush.generate_vapid_key(), "mailto:ops@example.com",
                         http=httpx2.Client(transport=httpx2.MockTransport(
                             lambda r: seen.append(r) or httpx2.Response(201))))
    assert len(wp.send(env.db, env.alex.id, "Piglet", "Hi")) == 1
    env.db.execute("UPDATE web_sessions SET expires_at = 1")
    env.db.commit()
    assert wp.send(env.db, env.alex.id, "Piglet", "Hi") == []
    retention.sweep(env.db, 2_000_000_000)
    assert laptop["endpoint"] not in endpoints()


class _Chunks:
    """A request body sent in chunks, counting how much the app pulled. Without a Content-Length
    header it goes chunked."""

    def __init__(self, data: bytes, chunk: int = 4096):
        self.data, self.chunk, self.sent = data, chunk, 0

    async def __aiter__(self):
        while self.sent < len(self.data):
            part = self.data[self.sent:self.sent + self.chunk]
            self.sent += len(part)
            yield part


def _post(env, user_id, path, body: _Chunks, declared: int | None = None):
    async def go():
        async with env.client_for(user_id) as c:
            headers = {"content-type": "application/json"}
            if declared is not None:
                headers["content-length"] = str(declared)
            return await c.post(path, content=body, headers=headers)
    return anyio.run(go)


def test_bodies_over_the_cap_are_refused_before_sign_in_is_checked(env):
    from piglet.server import MAX_BODY
    huge = b"{}" + b" " * (8 * 1024 * 1024)
    for path in (sp(env) + "/plaid/link-token", sp(env) + "/threads", "/app/auth/logout"):
        # Declared too large: refused without reading it.
        body = _Chunks(huge)
        assert _post(env, None, path, body, declared=len(huge)).status_code == 413, path
        assert body.sent <= body.chunk, path
        # Chunked, no Content-Length: refused once the stream passes the cap.
        body = _Chunks(huge)
        assert _post(env, None, path, body).status_code == 413, path
        assert body.sent <= MAX_BODY + body.chunk, path
    # Exactly the cap is fine (it reaches the session check), one byte over isn't.
    at_cap = b"{}" + b" " * (MAX_BODY - 2)
    assert _post(env, None, sp(env) + "/plaid/link-token", _Chunks(at_cap)).status_code == 401
    assert _post(env, None, sp(env) + "/plaid/link-token", _Chunks(at_cap + b" ")).status_code == 413
    assert _post(env, env.alex.id, sp(env) + "/plaid/link-token", _Chunks(at_cap)).status_code == 200
    assert _post(env, env.alex.id, sp(env) + "/plaid/link-token", _Chunks(at_cap),
                 declared=len(at_cap)).status_code == 200


def test_webhook_verifier_sees_the_exact_bytes_and_nothing_over_the_cap(env):
    from piglet.server import MAX_WEBHOOK_BODY
    from piglet.webhooks import WebhookRejected
    seen = []

    class Verifier:
        def verify(self, raw, token):
            seen.append(raw)
            raise WebhookRejected("test")
    env.svc.verifier = Verifier()
    raw = json.dumps({"webhook_type": "TRANSACTIONS", "pad": "x" * (MAX_WEBHOOK_BODY - 60)}).encode()
    raw += b" " * (MAX_WEBHOOK_BODY - len(raw))
    assert _post(env, None, "/plaid/webhook", _Chunks(raw, chunk=1000)).status_code == 401
    assert seen == [raw]
    over = _Chunks(raw + b" ")
    assert _post(env, None, "/plaid/webhook", over).status_code == 413
    assert _post(env, None, "/plaid/webhook", _Chunks(raw), declared=MAX_WEBHOOK_BODY + 1).status_code == 413
    assert seen == [raw]


def test_a_session_ends_its_lifetime_after_sign_in_however_much_it_is_used(env):
    """webauth.user_for: using a session doesn't extend it past session_ttl_seconds from sign-in."""
    from piglet.webauth import LAST_SEEN_WRITE_INTERVAL
    clock = [1_900_000_000.0]
    env.svc.auth._clock = lambda: clock[0]
    ttl = env.s.session_ttl_seconds

    async def go():
        async with env.client_for(env.alex.id) as c:
            steps = []
            for _ in range(4):  # used often, all through its lifetime
                clock[0] += ttl // 4 - 60
                steps.append((await c.get("/app/api/me")).status_code)
            assert steps == [200, 200, 200, 200]
            clock[0] += 4 * 60 + LAST_SEEN_WRITE_INTERVAL
            assert (await c.get("/app/api/me")).status_code == 401
    anyio.run(go)
