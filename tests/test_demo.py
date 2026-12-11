"""Demo spaces (demo.py): open sign-in, seeding, what a demo refuses, reset, the 30-day sweep,
account deletion, the demo model, and that nothing ever syncs or pushes for a demo."""

from __future__ import annotations

import json
import time
from datetime import date

import anyio
import httpx2
import pytest
from starlette.responses import Response

from piglet import demo, piggy_banks, proactive, purge, retention, webhooks
from piglet.agent import Agent, TurnRequest
from piglet.chat import ChatRunner, Hub
from piglet.config import Settings
from piglet.crypto import CredentialBox, generate_key
from piglet.db import connect, migrate
from piglet.message_push import MessagePush
from piglet.providers.fake import FakeProvider
from piglet.scope import Audience, scope_for
from piglet.server import Services, build_app
from piglet.spaces import create_space, create_user, get_user
from piglet.sync import sync_connection
from piglet.webauth import GoogleIdentity, WebAuth, resolve_login
from piglet.worker import SyncWorker

from .conftest import FakeBackend, block_text

BASE = "https://piglet.test"


class Classifier:
    def __init__(self) -> None:
        self.calls = 0

    async def classify(self, transcript):
        self.calls += 1
        return {"reply": False, "confidence": 0.9}


@pytest.fixture
def env(tmp_path):
    """A server with demos on (the default), an allowlisted operator, and a visitor who isn't."""
    s = Settings(data_dir=tmp_path, db_path=tmp_path / "p.sqlite3", gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="", plaid_webhook_url_override=None,
                 fake_plaid=True, public_base_url=BASE, google_client_id="gid",
                 allowed_emails=frozenset({"owner@example.com"}))
    db = connect(s.db_path)
    migrate(db)
    provider, box, hub = FakeProvider(), CredentialBox(generate_key()), Hub()
    main, demo_model = FakeBackend(), FakeBackend()
    main.model, demo_model.model = "main-model", "demo-model"
    runner = ChatRunner(Agent(s.db_path, main, demo_backend=demo_model), hub)
    auth = WebAuth(s, "secret")
    svc = Services(s, provider, box, auth, SyncWorker(s.db_path, provider, box), None, hub=hub, runner=runner,
                   classifier=Classifier(), demo_classifier=Classifier())
    app = build_app(svc)

    class Env:
        pass
    e = Env()
    e.s, e.db, e.svc, e.provider, e.main, e.demo_model = s, db, svc, provider, main, demo_model
    e.owner = create_user(db, "owner@example.com", "Olive")
    e.visitor = create_user(db, "visitor@example.com", "Vic")

    def call(user, method, path, body=None):
        resp = Response()
        auth.open_session(db, user.id, resp)
        cookie = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.session_cookie))
        name, _, value = cookie.split(";")[0].partition("=")

        async def go():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE,
                                          cookies={name: value},
                                          headers={"origin": BASE, "content-type": "application/json"}) as c:
                return await c.request(method, path, content=json.dumps(body) if body is not None else None)
        return anyio.run(go)
    e.call = call
    return e


def open_demo(env, user=None):
    r = env.call(user or env.visitor, "POST", "/app/api/demo", {"timezone": "America/Denver"})
    assert r.status_code == 200, r.text
    return r.json()["space_id"]


def jordan(db, sid):
    return db.execute("SELECT u.* FROM users u JOIN memberships m ON m.user_id = u.id "
                      "WHERE m.space_id = ? AND u.stand_in = 1", (sid,)).fetchone()


# ------------------------------------------------------------------- access --

def test_anyone_verified_can_sign_in_but_only_the_allowlist_creates_real_spaces(env):
    db = env.db
    ident = GoogleIdentity(sub="g-new", email="new@example.com", verified=True, given_name="New", picture="")
    assert resolve_login(db, ident, frozenset()) is None  # demos off: as before
    uid = resolve_login(db, ident, frozenset(), demo=True)
    assert uid and db.execute("SELECT count(*) FROM memberships WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    assert resolve_login(db, GoogleIdentity("g-u", "unverified@example.com", False, "U", ""), demo=True) is None

    me = env.call(env.visitor, "GET", "/app/api/me").json()
    assert me["account"] == {"can_create_space": False}
    assert me["demo"] == {"enabled": True, "space_id": None}
    r = env.call(env.visitor, "POST", "/app/api/spaces", {"name": "Mine"})
    assert r.status_code == 403 and "demo" in r.json()["error"]
    assert env.call(env.owner, "GET", "/app/api/me").json()["account"] == {"can_create_space": True}
    assert env.call(env.owner, "POST", "/app/api/spaces", {"name": "Ours"}).status_code == 200

    # With demos off, a visitor who isn't allowlisted, in a space or invited can't hold a session,
    # and anyone who can may create a space (as before demos).
    from piglet.spaces import may_create_space, may_use_app
    assert not may_use_app(db, env.visitor, env.s.allowed_emails, demo=False)
    assert may_use_app(db, env.visitor, env.s.allowed_emails, demo=True)
    assert may_create_space(db, env.visitor, env.s.allowed_emails, demo=False)
    assert not may_create_space(db, env.visitor, env.s.allowed_emails, demo=True)


def test_open_demo_is_idempotent_and_needs_demos_on(env):
    sid = open_demo(env)
    r = env.call(env.visitor, "POST", "/app/api/demo", {})
    assert r.json() == {"space_id": sid, "created": False}
    me = env.call(env.visitor, "GET", "/app/api/me").json()
    assert me["demo"]["space_id"] == sid and me["last_space_id"] == sid
    assert [(x["id"], x["kind"], x["role"], x["members"]) for x in me["spaces"]] == [(sid, "demo", "owner", 2)]
    detail = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}").json()
    assert detail["space"]["kind"] == "demo"
    assert [(m["display_name"], m["role"], m["stand_in"], m["email"]) for m in detail["members"]] == [
        ("Vic", "owner", False, "visitor@example.com"), ("Jordan", "member", True, "")]
    # Jordan's private card isn't in the visitor's view of the space.
    assert sorted(a["name"] for a in detail["accounts"]) == ["Everyday Visa", "Joint Checking", "Savings"]
    assert [c["institution_name"] for c in detail["connections"]] == ["Harbor Bank"]
    # One demo per person, even straight from the module.
    assert demo.get_or_create(env.db, get_user(env.db, env.visitor.id)) == (sid, False)


def test_demo_off_refuses_opening_one(tmp_path):
    from dataclasses import replace
    db = connect(tmp_path / "off.sqlite3")
    migrate(db)
    owner = create_user(db, "owner@example.com", "Olive")
    s = Settings(data_dir=tmp_path, db_path=tmp_path / "off.sqlite3", gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="", plaid_webhook_url_override=None,
                 fake_plaid=True, public_base_url=BASE, google_client_id="gid",
                 allowed_emails=frozenset({"owner@example.com"}), demo_mode="off")
    provider, box = FakeProvider(), CredentialBox(generate_key())
    auth = WebAuth(s, "secret")
    app = build_app(Services(s, provider, box, auth, SyncWorker(s.db_path, provider, box), None))
    resp = Response()
    auth.open_session(db, owner.id, resp)
    cookie = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.session_cookie))
    name, _, value = cookie.split(";")[0].partition("=")

    async def go():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, cookies={name: value},
                                      headers={"origin": BASE, "content-type": "application/json"}) as c:
            return await c.post("/app/api/demo", content="{}"), await c.get("/app/api/me")
    opened, me = anyio.run(go)
    assert opened.status_code == 404
    assert me.json()["demo"] == {"enabled": False, "space_id": None} and me.json()["account"]["can_create_space"]
    assert replace(s, demo_mode="open").demo_enabled  # (the default is open: Settings.from_env too)


def test_jordan_can_never_sign_in(env):
    import sqlite3
    sid = open_demo(env)
    j = jordan(env.db, sid)
    assert j["email"].endswith("@demo.invalid") and j["google_sub"] is None
    ident = GoogleIdentity(sub="g-jordan", email=j["email"], verified=True, given_name="Jordan", picture="")
    assert resolve_login(env.db, ident, frozenset({"*"}), demo=True) is None
    assert env.db.execute("SELECT google_sub FROM users WHERE id = ?", (j["id"],)).fetchone()[0] is None
    with pytest.raises(sqlite3.IntegrityError, match="stand-in"):
        env.db.execute("UPDATE users SET google_sub = 'g-x' WHERE id = ?", (j["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        env.db.execute("UPDATE users SET stand_in = 0 WHERE id = ?", (j["id"],))
    # Even holding a session (which sign-in never gives it), every request is refused.
    assert env.call(get_user(env.db, j["id"]), "GET", "/app/api/me").status_code == 401
    assert env.call(get_user(env.db, j["id"]), "GET", f"/app/api/spaces/{sid}").status_code == 401


# ------------------------------------------------------------------ seeding --

def test_seed_is_believable_and_written_by_the_usual_code(env):
    db = env.db
    sid = open_demo(env)
    log = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/log").json()["entries"]
    # The Visa's statement note is there only in the few days after its statement (the 28th).
    log = [e for e in log if e["label"] != "goal_statement"]
    assert [e["label"] for e in log] == ["demo_welcome", None, "sort_purchase", "budget_threshold", "large_txn",
                                         "recurring_change"]
    assert all(e["shared"] and e["authorKind"] == "system" for e in log)
    assert "Coastline Airlines" in log[4]["text"] and "Streamly" in log[5]["text"]
    assert "**Eating out** is down to" in log[3]["text"]
    assert [o["name"] for o in log[2]["payload"]["sort"]["options"]] and log[1]["kind"] == "thread_card"
    # Every alert is claimed, so the proactive loop never repeats one later.
    assert proactive.scan(db, time.time()) == []

    month = date.today().strftime("%Y-%m")
    pigs = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/piggy-banks").json()
    names = [p["name"] for p in pigs["piggy_banks"]]
    assert names == ["Groceries", "Eating out", "Fun money", "Home", "Lisbon trip", "Pay off the Visa"]
    assert [p["kind"] for p in pigs["piggy_banks"]][-2:] == ["save", "pay_down"]
    shared_cat = {c["name"] for p in pigs["piggy_banks"] for c in p["categories"] if c["shared"]}
    assert shared_cat == {"Shopping"} and pigs["to_sort"]["count"] == 1
    assert env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/piggy-banks/to-sort").json()["purchases"][0][
        "merchant"] == "Target"
    rec = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/recurring").json()
    assert {"Streamly", "Peak Fitness", "Tunebox"} <= {r["merchant"] for r in rec["subscriptions"]}
    assert "Yoga Loft" not in json.dumps(rec)  # Jordan's, private

    # Jordan's question, Piglet's canned reply and a proposal with a server-written summary.
    threads = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/threads").json()["threads"]
    assert len(threads) == 1
    msgs = env.call(env.visitor, "GET", f"/app/api/spaces/{sid}/threads/{threads[0]['id']}/messages").json()["messages"]
    j = jordan(db, sid)
    assert [m["authorKind"] for m in msgs] == ["user", "piglet"] and msgs[0]["authorUserId"] == j["id"]
    card = next(p for p in msgs[1]["parts"] if p["type"] == "proposal")
    prop = db.execute("SELECT * FROM proposals WHERE id = ?", (card["proposalId"],)).fetchone()
    assert prop["status"] == "pending" and prop["message_id"] == msgs[1]["id"] and card["summary"] == prop["summary"]
    assert "Eating out, $500/month" in prop["summary"]
    # Accepting it goes through the normal path.
    r = env.call(env.visitor, "POST", f"/app/api/spaces/{sid}/proposals/{prop['id']}/accept", {})
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "accepted"
    st = piggy_banks.status(db, scope_for(db, Audience(sid)), month)
    assert next(p for p in st["piggy_banks"] if p["name"] == "Eating out")["monthly_minor"] == 50_000

    # Transfers to savings and card payments are paired, and nothing has an access token.
    assert db.execute("SELECT count(*) FROM transactions WHERE space_id = ? AND is_transfer = 1", (sid,)).fetchone()[0] >= 4
    assert db.execute("SELECT count(*) FROM connections WHERE space_id = ? AND (provider != 'demo' "
                      "OR credential_enc IS NOT NULL)", (sid,)).fetchone()[0] == 0


def test_seed_is_deterministic_and_dated_from_today():
    today = date(2026, 3, 1)
    a, b = demo.plan("sp_X", today), demo.plan("sp_X", today)
    assert a == b and demo.plan("sp_Y", today) != a
    assert max(t.day for t in a) == today and min(t.day for t in a) >= date(2025, 11, 26)
    # This month's eating out is the same on any day: 84% of $400.
    for d in (date(2026, 3, 1), date(2026, 10, 17), date(2026, 12, 31)):
        dining = sum(-t.amount for t in demo.plan("sp_X", d) if t.detailed == "FOOD_AND_DRINK_RESTAURANT"
                     and t.day.month == d.month and t.account == "card")
        assert dining == 33_600


@pytest.mark.parametrize("day", ["2026-01-01", "2026-02-28", "2026-10-17", "2026-12-31"])
def test_seed_works_on_any_day(day):
    db = connect(":memory:")
    migrate(db)
    v = create_user(db, "v@example.com", "V")
    at = time.mktime(time.strptime(day + " 12", "%Y-%m-%d %H"))
    sid, created = demo.get_or_create(db, v, at=at)
    assert created
    labels = [r["label"] for r in db.execute("SELECT label FROM log_entries WHERE space_id = ? ORDER BY id", (sid,))]
    assert labels[-1] == "demo_welcome" and "budget_threshold" in labels and "large_txn" in labels
    series = {r[0] for r in db.execute("SELECT merchant_name FROM recurring_series WHERE space_id = ?", (sid,))}
    assert {"Shell", "Chevron", "Bookshop on Main", "Target"}.isdisjoint(series)


# ------------------------------------------------------------- restrictions --

def test_what_a_demo_refuses(env):
    db = env.db
    sid = open_demo(env)
    sp = f"/app/api/spaces/{sid}"
    j = jordan(db, sid)
    mine = db.execute("SELECT id FROM connections WHERE space_id = ? AND owner_user_id = ?", (sid, env.visitor.id)).fetchone()[0]
    j_acct = db.execute("SELECT id FROM accounts WHERE space_id = ? AND visibility = 'private'", (sid,)).fetchone()[0]
    refused = [
        ("POST", "/invites", {"email": "friend@example.com"}),
        ("DELETE", "/invites/inv_01M54C0000000000000000000A", {}),
        ("PATCH", f"/members/{j['id']}", {"role": "owner"}),
        ("DELETE", f"/members/{j['id']}", {}),
        ("POST", "/plaid/link-token", {}),
        ("POST", "/plaid/exchange", {"public_token": "public-x"}),
        ("POST", f"/connections/{mine}/reconnect", {}),
        ("POST", f"/connections/{mine}/reconnected", {}),
        ("POST", f"/connections/{mine}/refresh", {}),
        ("DELETE", f"/connections/{mine}", {}),
    ]
    for method, path, body in refused:
        r = env.call(env.visitor, method, sp + path, body)
        assert (r.status_code, r.json().get("code")) == (403, "demo"), (method, path, r.text)
    assert env.provider.last_link == {} and env.provider.removed == [] and env.provider.refreshed == []
    # Only Jordan could change Jordan's card (as anywhere).
    assert env.call(env.visitor, "PATCH", f"{sp}/accounts/{j_acct}", {"visibility": "shared"}).status_code == 403
    # What's fine: renaming, alert settings, the visitor's own accounts, sorting, conversations.
    assert env.call(env.visitor, "PATCH", sp, {"name": "Playground", "large_txn_minor": 25_000}).status_code == 200
    card = db.execute("SELECT id FROM accounts WHERE space_id = ? AND name = 'Everyday Visa'", (sid,)).fetchone()[0]
    assert env.call(env.visitor, "PATCH", f"{sp}/accounts/{card}", {"include_in_budget": False}).status_code == 200
    assert env.call(env.visitor, "POST", sp + "/threads", {"shared": False, "title": "Mine"}).status_code == 200


def test_leaving_a_demo_deletes_it_and_reset_starts_over(env):
    db = env.db
    sid = open_demo(env)
    old_jordan = jordan(db, sid)["id"]
    r = env.call(env.visitor, "POST", f"/app/api/spaces/{sid}/demo/reset", {})
    assert r.status_code == 200
    new = r.json()["space_id"]
    assert new != sid and db.execute("SELECT count(*) FROM spaces WHERE id = ?", (sid,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM users WHERE id = ?", (old_jordan,)).fetchone()[0] == 0
    assert jordan(db, new) is not None and env.call(env.visitor, "GET", "/app/api/me").json()["demo"]["space_id"] == new
    # Only a demo resets.
    real = create_space(db, "Real", env.owner)
    assert env.call(env.owner, "POST", f"/app/api/spaces/{real}/demo/reset", {}).status_code == 400

    r = env.call(env.visitor, "DELETE", f"/app/api/spaces/{new}/members/{env.visitor.id}", {})
    assert r.json() == {"ok": True, "deleted": True}
    assert db.execute("SELECT count(*) FROM users WHERE stand_in = 1").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM spaces WHERE kind = 'demo'").fetchone()[0] == 0
    # Deleting one (no passkey check needed) also works, and a new one can be opened after.
    sid3 = open_demo(env)
    assert env.call(env.visitor, "DELETE", f"/app/api/spaces/{sid3}", {}).status_code == 200
    assert env.provider.removed == []
    # Nothing of any demo is left: only the real space's own rows remain.
    for table in ("connections", "accounts", "transactions", "threads", "proposals", "log_entries", "piggy_banks",
                  "memories", "recurring_series", "alerts_sent", "audit_events"):
        assert db.execute(f"SELECT count(*) FROM {table} WHERE space_id != ?", (real,)).fetchone()[0] == 0, table
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


# ------------------------------------------------------------------ retention --

def test_unused_demos_are_swept_after_30_days(env):
    db = env.db
    sid = open_demo(env)
    other = open_demo(env, env.owner)
    t = time.time()
    db.execute("UPDATE spaces SET last_active_at = ? WHERE id = ?", (int(t) - 31 * 86400, sid))
    db.execute("UPDATE spaces SET last_active_at = ? WHERE id = ?", (int(t) - 29 * 86400, other))
    real = create_space(db, "Real", env.owner)
    db.execute("UPDATE spaces SET created_at = 0 WHERE id = ?", (real,))
    counts = retention.sweep(db, t)
    assert counts["demo_spaces"] == 1
    assert {r[0] for r in db.execute("SELECT id FROM spaces")} == {other, real}
    assert db.execute("SELECT count(*) FROM users WHERE stand_in = 1").fetchone()[0] == 1

    # Using a demo (any request in it, conversations included) keeps it.
    db.execute("UPDATE spaces SET last_active_at = ? WHERE id = ?", (int(t) - 29 * 86400, other))
    assert env.call(env.owner, "GET", f"/app/api/spaces/{other}/threads").status_code == 200
    assert db.execute("SELECT last_active_at FROM spaces WHERE id = ?", (other,)).fetchone()[0] >= int(t)
    assert retention.sweep(db, t + 29 * 86400)["demo_spaces"] == 0
    assert retention.sweep(db, t + 31 * 86400)["demo_spaces"] == 1


def test_deleting_your_account_deletes_your_demo_and_jordan(env):
    db = env.db
    sid = open_demo(env)
    plan = env.call(env.visitor, "GET", "/app/api/account/deletion").json()["spaces"]
    assert [(p["id"], p["action"]) for p in plan] == [(sid, "delete")]
    assert env.call(env.visitor, "DELETE", "/app/api/account", {}).status_code == 200
    assert db.execute("SELECT count(*) FROM spaces").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM users WHERE stand_in = 1").fetchone()[0] == 0
    assert env.call(get_user(db, env.visitor.id), "GET", "/app/api/me").status_code == 401


# ------------------------------------------------------------- model and push --

def test_demo_spaces_use_the_demo_model(env):
    db = env.db
    sid = open_demo(env)
    real = create_space(db, "Real", env.owner)
    env.demo_model.script = [[block_text("Demo answer.")]]
    env.main.script = [[block_text("Real answer.")]]

    async def turns():
        from piglet import conversation
        agent = env.svc.runner.agent
        t1 = conversation.create_thread(db, sid, env.visitor.id, shared=False)
        conversation.add_message(db, t1, author_kind="user", author_user_id=env.visitor.id, text="hi")
        await agent.run(TurnRequest(t1["id"], env.visitor.id, None), lambda e: None)
        t2 = conversation.create_thread(db, real, env.owner.id, shared=False)
        conversation.add_message(db, t2, author_kind="user", author_user_id=env.owner.id, text="hi")
        await agent.run(TurnRequest(t2["id"], env.owner.id, None), lambda e: None)
        # The weekly summary (a log turn) in a demo also runs on the demo model.
        env.demo_model.script = [[block_text("**Quiet week.**")]]
        await agent.run(TurnRequest(None, None, None, instruction="weekly", log_audience=Audience(sid),
                                    log_label="weekly"), lambda e: None)
    anyio.run(turns)
    assert len(env.demo_model.calls) == 2 and len(env.main.calls) == 1
    # Same daily budget: the visitor's tokens are counted like anyone's.
    assert db.execute("SELECT tokens FROM usage_daily WHERE user_id = ?", (env.visitor.id,)).fetchone()[0] == 120

    # The reply classifier: the demo's own in a demo's shared conversation.
    thread = db.execute("SELECT id FROM threads WHERE space_id = ? AND audience = 'shared'", (sid,)).fetchone()[0]
    r = env.call(env.visitor, "POST", f"/app/api/spaces/{sid}/threads/{thread}/messages", {"text": "nice"})
    assert r.json()["reply"]["reason"] == "classifier"
    assert (env.svc.demo_classifier.calls, env.svc.classifier.calls) == (1, 0)


def test_nothing_is_pushed_to_or_from_jordan(env):
    db = env.db
    sid = open_demo(env)
    j = jordan(db, sid)
    sent = []

    class Push:
        def send(self, db, uid, title, body, url="/app/"):
            sent.append(uid)
            return []
    mp = MessagePush(env.s.db_path, env.svc.hub, Push())
    jordans_msg = db.execute("SELECT id, thread_id FROM messages WHERE author_user_id = ?", (j["id"],)).fetchone()
    assert mp.send(db, jordans_msg["thread_id"], jordans_msg["id"], set()) == []
    piglets = db.execute("SELECT id, thread_id FROM messages WHERE author_kind = 'piglet'").fetchone()
    assert mp.send(db, piglets["thread_id"], piglets["id"], set()) == [env.visitor.id]
    p = proactive.Proactive(env.s.db_path, env.svc.hub, push=Push())
    entry = db.execute("SELECT id FROM log_entries WHERE space_id = ? AND label = 'large_txn'", (sid,)).fetchone()[0]
    p._send_push(db, proactive.NewEntry(entry, sid, Audience(sid), "Large charge"), "x")
    assert j["id"] not in sent and sent.count(env.visitor.id) == 2

    from piglet.webpush import WebPush, generate_vapid_key, subscribe
    subscribe(db, j["id"], {"endpoint": "https://fcm.googleapis.com/x", "p256dh": "k", "auth": "a"})
    assert WebPush(generate_vapid_key(), "mailto:x@example.com").send(db, j["id"], "t", "b") == []


# ----------------------------------------------------------- sync and webhooks --

def test_sync_polls_and_webhooks_ignore_demo_connections(env):
    db = env.db
    sid = open_demo(env)
    conns = [r["id"] for r in db.execute("SELECT id FROM connections WHERE space_id = ?", (sid,))]
    assert len(conns) == 2
    db.execute("UPDATE connections SET last_synced_at = 0 WHERE space_id = ?", (sid,))
    worker = env.svc.worker
    assert worker.queue_due_polls(db) == 0 and worker.run_pending() == 0
    for cid in conns:
        assert sync_connection(db, env.provider, env.svc.box, cid).status == "demo"
    assert env.provider.cursors_seen == []
    assert db.execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 0
    for n in (1, 2):
        out = webhooks.handle(db, {"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE",
                                   "item_id": f"demo-{sid}-{n}"})
        assert out.action == "unknown_item" and not out.sync
    # Deleting it never calls the provider (there's nothing at Plaid).
    purge.delete_demo(db, sid, reason="test")
    assert env.provider.removed == []
    with pytest.raises(purge.AccessError):
        purge.delete_demo(db, create_space(db, "Real", env.owner), reason="test")


def test_a_demo_folds_its_older_alerts_behind_earlier():
    db = connect(":memory:")
    migrate(db)
    v = create_user(db, "v@example.com", "V")
    sid, _ = demo.get_or_create(db, v)
    from piglet.spaces import joined_by_invite_at
    joined = joined_by_invite_at(db, sid, v.id)
    assert joined is not None
    before = {r[0] for r in db.execute("SELECT label FROM log_entries WHERE space_id = ? AND created_at < ?", (sid, joined))}
    after = {r[0] for r in db.execute("SELECT label FROM log_entries WHERE space_id = ? AND created_at >= ?", (sid, joined))}
    # The older alerts fold away; today's alert, the sorting question, Jordan's conversation and
    # the welcome stay in view.
    assert before == {"recurring_change", "large_txn"}
    assert {"budget_threshold", "sort_purchase", "demo_welcome"} <= after


def test_cli_webhook_commands_skip_demo_banks(tmp_path, monkeypatch, capsys):
    """dev-piglet.sh runs set-webhooks on start: a demo's made-up banks have no Plaid Item."""
    from cryptography.fernet import Fernet

    from piglet import cli
    monkeypatch.chdir(tmp_path)  # no .env here
    for k, v in {"DATA_DIR": str(tmp_path), "PIGLET_DB": str(tmp_path / "cli.sqlite3"), "PLAID_ENV": "sandbox",
                 "PIGLET_FAKE_PLAID": "1", "PIGLET_FERNET_KEY": Fernet.generate_key().decode(),
                 "PUBLIC_BASE_URL": "https://piglet.test"}.items():
        monkeypatch.setenv(k, v)
    cli.main(["init"])
    db = connect(str(tmp_path / "cli.sqlite3"))
    sid, _ = demo.get_or_create(db, create_user(db, "v@example.com", "V"))
    demo_bank = db.execute("SELECT id FROM connections WHERE space_id = ?", (sid,)).fetchone()[0]
    db.close()
    cli.main(["set-webhooks"])
    assert demo_bank not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no such connection"):
        cli.main(["fire-webhook", "--connection", demo_bank])
