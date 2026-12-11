"""Spaces: first-run setup, invites that need accepting, roles, leaving, removal, deletion,
and isolation between spaces (see docs/plans/data-model.md, "Spaces")."""

from __future__ import annotations

import asyncio
import json

import anyio
import httpx2
import pytest
from starlette.responses import Response

from piglet import conversation as cv
from piglet import purge
from piglet.chat import Hub
from piglet.config import Settings
from piglet.providers.base import SyncBatch
from piglet.scope import Audience, scope_for
from piglet.server import Services, build_app
from piglet.spaces import AccessError, create_space, create_user, invite, set_role
from piglet.webauth import WebAuth
from piglet.worker import SyncWorker

from .conftest import acct, txn

BASE = "https://piglet.test"


@pytest.fixture
def api(home):
    s = Settings(data_dir=home.path.parent, db_path=home.path, gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="", plaid_webhook_url_override=None,
                 fake_plaid=True, public_base_url=BASE, google_client_id="gid",
                 allowed_emails=frozenset({"alex@example.com", "solo@example.com"}),
                 demo_mode="off")  # sign-in as before demo spaces (test_demo.py covers them on)
    auth = WebAuth(s, "secret")
    home.svc = Services(s, home.provider, home.box, auth, SyncWorker(home.path, home.provider, home.box), None)
    app = build_app(home.svc)

    def call(user, method, path, body=None):
        resp = Response()
        auth.open_session(home.db, user.id, resp)
        cookie = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.session_cookie))
        name, _, value = cookie.split(";")[0].partition("=")

        async def go():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE,
                                          cookies={name: value},
                                          headers={"origin": BASE, "content-type": "application/json"}) as c:
                return await c.request(method, path, content=json.dumps(body) if body is not None else None)
        return anyio.run(go)
    home.call = call
    home.sp = lambda sid=None: f"/app/api/spaces/{sid or home.sid}"
    return home


def test_first_run_create_a_space(api):
    solo = create_user(api.db, "solo@example.com", "Solo")
    me = api.call(solo, "GET", "/app/api/me").json()
    assert me["spaces"] == [] and me["invites"] == [] and me["last_space_id"] is None
    assert api.call(solo, "POST", "/app/api/spaces", {"name": "  "}).status_code == 400
    sid = api.call(solo, "POST", "/app/api/spaces", {"name": "My  money", "timezone": "America/Denver"}).json()["space_id"]
    space = api.call(solo, "GET", api.sp(sid)).json()
    assert space["space"]["name"] == "My money" and space["space"]["timezone"] == "America/Denver"
    assert [m["role"] for m in space["members"]] == ["owner"]
    # Opening a space makes it the one the app opens to next time.
    assert api.call(solo, "GET", "/app/api/me").json()["last_space_id"] == sid


def test_invites_must_be_accepted_and_only_by_the_invitee(api):
    pat = create_user(api.db, "pat@example.com", "Pat")
    inv = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "Pat@Example.com"}).json()["invite_id"]
    # Inviting again returns the same live invite; members can't be invited.
    assert api.call(api.alex, "POST", api.sp() + "/invites", {"email": "pat@example.com"}).json()["invite_id"] == inv
    assert api.call(api.alex, "POST", api.sp() + "/invites", {"email": "sam@example.com"}).status_code == 400
    # Members can't invite.
    assert api.call(api.sam, "POST", api.sp() + "/invites", {"email": "x@example.com"}).status_code == 403

    me = api.call(pat, "GET", "/app/api/me").json()
    assert me["spaces"] == [] and [(i["space_name"], i["invited_by"]) for i in me["invites"]] == [("Home", "Alex")]
    assert api.call(pat, "GET", api.sp()).status_code == 404  # not a member yet
    # Someone else can't answer Sam's invite.
    assert api.call(api.sam, "POST", f"/app/api/invites/{inv}/accept", {}).status_code == 403
    assert api.call(pat, "POST", f"/app/api/invites/{inv}/decline", {}).status_code == 200
    # Declined, not allowlisted and in no space: Sam has nothing to sign in to any more.
    assert api.call(pat, "GET", "/app/api/me").status_code == 401

    inv2 = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "pat@example.com"}).json()["invite_id"]
    assert api.call(api.alex, "GET", api.sp()).json()["pending_invites"][0]["email"] == "pat@example.com"
    assert api.call(api.sam, "GET", api.sp()).json()["pending_invites"] == []  # owners only
    # Everyone already in the space hears that someone joined, so their open apps refresh names.
    _, alex_live = api.svc.hub.subscribe(api.sid, api.alex.id)
    assert api.call(pat, "POST", f"/app/api/invites/{inv2}/accept", {}).json()["space_id"] == api.sid
    assert alex_live.get_nowait() == {"type": "space"}
    assert [m["display_name"] for m in api.call(pat, "GET", api.sp()).json()["members"]] == ["Alex", "Sam", "Pat"]


def test_an_invite_is_emailed_through_resend_with_escaped_names(api):
    from piglet.mailer import Mailer
    sent = []

    def resend(request):
        sent.append((request.headers, json.loads(request.content)))
        return httpx2.Response(200, json={"id": "em_1"})
    api.svc.mailer = Mailer("re_test", "Piglet <piglet@example.com>", "piglet-invite",
                            http=httpx2.Client(transport=httpx2.MockTransport(resend)))
    api.db.execute("UPDATE spaces SET name = ? WHERE id = ?", ("Home <b>&</b>", api.sid))
    r = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "Pat@Example.com"}).json()
    assert r["emailed"] is True
    headers, body = sent[0]
    assert headers["authorization"] == "Bearer re_test" and headers["idempotency-key"] == f"invite/{r['invite_id']}"
    assert body["to"] == ["pat@example.com"] and body["from"] == "Piglet <piglet@example.com>"
    assert body["subject"] == "Alex wants to share Home <b>&</b> with you on Piglet"  # plain text
    assert body["template"] == {"id": "piglet-invite", "variables": {
        "INVITER_NAME": "Alex", "SPACE_NAME": "Home &lt;b&gt;&amp;&lt;/b&gt;",
        "INVITED_EMAIL": "pat@example.com", "APP_URL": f"{BASE}/app/"}}

    # Resend failing (or unreachable) doesn't fail the invite; the app says it wasn't emailed.
    api.svc.mailer = Mailer("re_test", "Piglet <piglet@example.com>", "piglet-invite",
                            http=httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(422))))
    r2 = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "lee@example.com"})
    assert r2.status_code == 200 and r2.json()["emailed"] is False
    api.svc.mailer = None
    assert api.call(api.alex, "POST", api.sp() + "/invites", {"email": "kim@example.com"}).json()["emailed"] is False


def test_invite_emails_are_limited_per_inviter_and_per_address(api):
    from piglet.mailer import Mailer
    from piglet.server import INVITE_EMAILS_PER_ADDRESS_PER_DAY, INVITE_EMAILS_PER_DAY
    sent = []

    def resend(request):
        sent.append(json.loads(request.content)["to"][0])
        return httpx2.Response(200, json={"id": "em_1"})
    api.svc.mailer = Mailer("re_test", "Piglet <piglet@example.com>", "piglet-invite",
                            http=httpx2.Client(transport=httpx2.MockTransport(resend)))
    # Revoking and inviting the same address again stops after a few emails.
    for _ in range(INVITE_EMAILS_PER_ADDRESS_PER_DAY):
        r = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "pat@example.com"})
        assert r.status_code == 200 and r.json()["emailed"] is True
        assert api.call(api.alex, "DELETE", api.sp() + f"/invites/{r.json()['invite_id']}", {}).status_code == 200
    r = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "PAT@example.com"})
    assert r.status_code == 429 and "tomorrow" in r.json()["error"]
    # And one person can email only so many addresses a day.
    for i in range(INVITE_EMAILS_PER_DAY - INVITE_EMAILS_PER_ADDRESS_PER_DAY):
        assert api.call(api.alex, "POST", api.sp() + "/invites", {"email": f"p{i}@example.com"}).status_code == 200
    assert api.call(api.alex, "POST", api.sp() + "/invites", {"email": "one.more@example.com"}).status_code == 429
    assert len(sent) == INVITE_EMAILS_PER_DAY
    assert api.db.execute("SELECT count(*) FROM invites WHERE email = 'one.more@example.com'").fetchone()[0] == 0


def test_revoked_invite_cant_be_used(api):
    pat = create_user(api.db, "pat@example.com", "Pat")
    inv = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "pat@example.com"}).json()["invite_id"]
    assert api.call(api.sam, "DELETE", api.sp() + f"/invites/{inv}", {}).status_code == 403
    assert api.call(api.alex, "DELETE", api.sp() + f"/invites/{inv}", {}).status_code == 200
    # Not allowlisted, no space and no invite left: Sam can't hold a session at all.
    assert api.call(pat, "POST", f"/app/api/invites/{inv}/accept", {}).status_code == 401
    assert api.call(pat, "GET", "/app/api/me").status_code == 401
    # An allowlisted person can't use someone else's invite either.
    solo = create_user(api.db, "solo@example.com", "Solo")
    inv2 = api.call(api.alex, "POST", api.sp() + "/invites", {"email": "pat@example.com"}).json()["invite_id"]
    assert api.call(solo, "POST", f"/app/api/invites/{inv2}/accept", {}).status_code == 403


def test_spaces_never_see_each_other(api):
    """Alex is in two spaces. Each sees only its own banks, threads and log, even for him."""
    work = create_space(api.db, "Side business", api.alex)
    api.provider.will_link("Biz Bank")
    cid = api.call(api.alex, "POST", api.sp(work) + "/plaid/exchange", {"public_token": "p"}).json()["connection_id"]
    api.provider.queue(list(api.provider.items)[-1], SyncBatch(accounts=[acct("biz")], added=[txn("biz", -1_000)]))
    api.svc.worker.run_pending()
    biz = api.account_id("biz")

    assert scope_for(api.db, Audience(work, api.alex.id)).account_ids == {biz}
    assert biz not in scope_for(api.db, Audience(api.sid, api.alex.id)).account_ids
    home_view = api.call(api.alex, "GET", api.sp()).json()
    assert biz not in [a["id"] for a in home_view["accounts"]] and cid not in [c["id"] for c in home_view["connections"]]
    # Objects from one space can't be reached through another's path.
    assert api.call(api.alex, "PATCH", api.sp() + f"/accounts/{biz}", {"hidden": True}).status_code == 404
    assert api.call(api.alex, "POST", api.sp() + f"/connections/{cid}/reconnect", {}).status_code == 404
    t = cv.create_thread(api.db, work, api.alex.id, shared=True)
    assert api.call(api.alex, "GET", api.sp() + f"/threads/{t['id']}/messages").status_code == 404
    assert t["id"] not in [x["id"] for x in api.call(api.alex, "GET", api.sp() + "/threads").json()["threads"]]
    # Sam isn't in the work space: it doesn't exist for her.
    assert api.call(api.sam, "GET", api.sp(work)).status_code == 404
    assert api.call(api.sam, "GET", api.sp(work) + "/threads").status_code == 404
    assert [s["name"] for s in api.call(api.alex, "GET", "/app/api/me").json()["spaces"]] == ["Home", "Side business"]


def test_roles_and_the_last_owner(api):
    db, a, s = api.db, api.alex, api.sam
    assert api.call(s, "PATCH", api.sp(), {"name": "Mine"}).status_code == 403
    assert api.call(s, "PATCH", api.sp() + f"/members/{a.id}", {"role": "member"}).status_code == 403
    assert api.call(s, "DELETE", api.sp() + f"/members/{a.id}", {}).status_code == 403
    assert api.call(s, "DELETE", api.sp(), {}).status_code == 403
    # The only owner can't step down or leave.
    with pytest.raises(AccessError, match="at least one owner"):
        set_role(db, api.sid, a.id, a.id, "member")
    r = api.call(a, "DELETE", api.sp() + f"/members/{a.id}", {})
    assert r.status_code == 403 and "someone else an owner" in r.json()["error"]
    assert api.call(a, "PATCH", api.sp() + f"/members/{s.id}", {"role": "owner"}).status_code == 200
    assert api.call(s, "PATCH", api.sp(), {"name": "Our place"}).status_code == 200
    assert api.call(a, "PATCH", api.sp() + f"/members/{a.id}", {"role": "member"}).status_code == 200
    assert api.call(a, "GET", api.sp()).json()["space"] == {"id": api.sid, "name": "Our place", "currency": "USD",
                                                             "timezone": "America/Denver", "large_txn_minor": 50000,
                                                             "role": "member", "kind": "standard",
                                                             "joined_at": None}  # Alex made it
    # Alone in a space, you delete it rather than leave it.
    solo = create_space(db, "Solo", a)
    r = api.call(a, "DELETE", api.sp(solo) + f"/members/{a.id}", {})
    assert r.status_code == 403 and "delete the space" in r.json()["error"]


def test_removing_a_member_deletes_their_banks_and_private_things(api):
    db, a, s = api.db, api.alex, api.sam
    s_card = api.account_id("s-card")
    s_token = db.execute("SELECT c.credential_enc FROM connections c WHERE c.owner_user_id = ?", (s.id,)).fetchone()[0]
    shared = cv.create_thread(db, api.sid, s.id, shared=True)
    kept = cv.add_message(db, shared, author_kind="user", author_user_id=s.id, text="see you at 6")
    private = cv.create_thread(db, api.sid, s.id, shared=False)
    cv.add_message(db, private, author_kind="user", author_user_id=s.id, text="my secret plan")
    cv.remember(db, Audience(api.sid, s.id), "Saving for a surprise")
    cv.remember(db, Audience(api.sid), "Japan trip in May")

    preview = api.call(a, "GET", api.sp() + f"/members/{s.id}/removal").json()
    assert preview == {"banks": ["Card Co"], "private_threads": 1}
    assert api.call(s, "GET", api.sp() + f"/members/{a.id}/removal").status_code == 403
    assert api.call(a, "DELETE", api.sp() + f"/members/{s.id}", {}).status_code == 200

    assert api.box.open(s_token) in api.provider.removed  # the Plaid Item is gone too
    assert db.execute("SELECT count(*) FROM connections WHERE owner_user_id = ?", (s.id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM accounts WHERE id = ?", (s_card,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM transactions WHERE account_id = ?", (s_card,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM threads WHERE id = ?", (private["id"],)).fetchone()[0] == 0
    assert [m["text"] for m in cv.memories_for(db, Audience(api.sid, a.id))] == ["Japan trip in May"]
    assert db.execute("SELECT count(*) FROM memories WHERE audience_user_id = ?", (s.id,)).fetchone()[0] == 0
    # Their messages in shared threads stay.
    assert db.execute("SELECT text FROM messages WHERE id = ?", (kept["id"],)).fetchone()[0] == "see you at 6"
    # Alex's banks are untouched.
    assert scope_for(db, Audience(api.sid, a.id)).account_ids == {api.account_id("joint"), api.account_id("a-card")}
    # Sam isn't allowlisted and has no other space: she's signed out.
    assert api.call(s, "GET", "/app/api/me").status_code == 401


def test_invites_a_removed_owner_sent_end_with_their_membership(api):
    db, a, s = api.db, api.alex, api.sam
    from piglet.spaces import accept_invites_for, pending_invites_for
    set_role(db, api.sid, a.id, s.id, "owner")
    theirs = invite(db, api.sid, s.id, "sam.other@example.com")
    ours = invite(db, api.sid, a.id, "pat@example.com")
    purge.remove_member(db, api.provider, api.box, api.sid, a.id, s.id)
    revoked = {r["id"]: r["revoked_at"] for r in db.execute("SELECT id, revoked_at FROM invites")}
    assert revoked[theirs] is not None and revoked[ours] is None
    assert pending_invites_for(db, "sam.other@example.com") == []
    other = create_user(db, "sam.other@example.com", "Sam again")
    assert accept_invites_for(db, other) == []


def test_leaving_unpairs_transfers_into_the_leavers_accounts(api):
    db, a, s = api.db, api.alex, api.sam
    s_conn = db.execute("SELECT id FROM connections WHERE owner_user_id = ?", (s.id,)).fetchone()[0]
    s_tok = [t for t, item in api.provider.items.items() if item.institution_name == "Card Co"][0]
    a_conn = db.execute("SELECT id FROM connections WHERE owner_user_id = ?", (a.id,)).fetchone()[0]
    a_tok = [t for t, item in api.provider.items.items() if item.institution_name == "Big Bank"][0]
    api.sync(a_conn, a_tok, SyncBatch(added=[txn("joint", -40_000, merchant=None, description="CARD PAYMENT",
                                                 primary="TRANSFER_OUT", date="2026-10-08")]))
    api.sync(s_conn, s_tok, SyncBatch(added=[txn("s-card", 40_000, merchant=None, description="PAYMENT THANK YOU",
                                                 primary="TRANSFER_IN", date="2026-10-09")]))
    assert db.execute("SELECT count(*) FROM transactions WHERE is_transfer = 1").fetchone()[0] == 2
    assert api.call(s, "DELETE", api.sp() + f"/members/{s.id}", {}).status_code == 200
    row = db.execute("SELECT is_transfer, transfer_pair_id FROM transactions WHERE raw_description = 'CARD PAYMENT'").fetchone()
    assert tuple(row) == (0, None)


def test_deleting_a_space_removes_everything_in_it(api):
    db, a = api.db, api.alex
    other = create_space(db, "Other", a)
    t = cv.create_thread(db, api.sid, a.id, shared=True)
    cv.add_message(db, t, author_kind="user", author_user_id=a.id, text="hi")
    cv.remember(db, Audience(api.sid), "a memory")
    invite(db, api.sid, a.id, "later@example.com")
    tokens = list(api.provider.items)
    assert api.call(a, "DELETE", api.sp(), {}).status_code == 200
    assert sorted(api.provider.removed) == sorted(tokens)
    tables = [t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
              if "space_id" in [c[1] for c in db.execute(f"PRAGMA table_info({t})")]]
    assert len(tables) > 10
    for table in tables:
        assert db.execute(f"SELECT count(*) FROM {table} WHERE space_id = ?", (api.sid,)).fetchone()[0] == 0, table
    assert db.execute("SELECT count(*) FROM spaces WHERE id = ?", (api.sid,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert [s["id"] for s in api.call(a, "GET", "/app/api/me").json()["spaces"]] == [other]
    assert api.call(a, "GET", api.sp()).status_code == 404


def test_hub_drop_ends_streams_for_removed_people():
    async def go():
        hub = Hub()
        _, qa = hub.subscribe("sp_a", "usr_1")
        _, qb = hub.subscribe("sp_a", "usr_2")
        _, qc = hub.subscribe("sp_b", "usr_2")
        hub.drop("sp_a", "usr_2")
        hub.publish(Audience("sp_a"), {"n": 1})
        return qa.get_nowait(), qb.get_nowait(), qc.empty()
    assert asyncio.run(go()) == ({"n": 1}, None, True)


def test_purge_helpers_refuse_without_permission(api):
    with pytest.raises(AccessError):
        purge.delete_space(api.db, api.provider, api.box, api.sid, api.sam.id)
    with pytest.raises(AccessError):
        purge.remove_member(api.db, api.provider, api.box, api.sid, api.sam.id, api.alex.id)
    assert api.provider.removed == []
