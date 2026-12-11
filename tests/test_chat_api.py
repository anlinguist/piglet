"""The conversation API end to end through the ASGI app, with a scripted model."""

from __future__ import annotations

import json

import anyio
import httpx2
import pytest
from starlette.responses import Response

from piglet.agent import Agent
from piglet.attachments import Store, files_dir
from piglet.categories import ids_by_key
from piglet.chat import MAX_PER_USER, ChatRunner, Hub
from piglet.config import Settings
from piglet.scope import Audience
from piglet.server import Services, build_app
from piglet.webauth import WebAuth
from piglet.worker import SyncWorker

from .conftest import FakeBackend, block_text, block_tool

BASE = "https://piglet.test"


class Classifier:
    def __init__(self, reply):
        self.reply, self.calls, self.tokens = reply, 0, 0

    async def classify(self, transcript):
        self.calls += 1
        return {"reply": self.reply, "confidence": 0.95, "tokens": self.tokens}


@pytest.fixture
def api(home):
    s = Settings(data_dir=home.path.parent, db_path=home.path, gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="",
                 plaid_webhook_url_override=None, fake_plaid=True, public_base_url=BASE, google_client_id="gid")
    backend = FakeBackend()
    hub = Hub()
    files = Store(files_dir(home.path), home.box)
    agent = Agent(home.path, backend, files=files)
    runner = ChatRunner(agent, hub)
    classifier = Classifier(reply=False)
    auth = WebAuth(s, "secret")
    svc = Services(s, home.provider, home.box, auth, SyncWorker(home.path, home.provider, home.box), None,
                   hub=hub, runner=runner, classifier=classifier, files=files)
    app = build_app(svc)

    def client(user):
        resp = Response()
        auth.open_session(home.db, user.id, resp)
        cookies = {}
        for h in resp.headers.getlist("set-cookie"):
            name, _, value = h.split(";")[0].partition("=")
            if name == auth.session_cookie:
                cookies[name] = value
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, cookies=cookies,
                                  headers={"origin": BASE, "content-type": "application/json"})
    home.sp = f"/app/api/spaces/{home.sid}"
    home.client, home.backend, home.runner, home.classifier, home.hub = client, backend, runner, classifier, hub
    home.files, home.app = files, app
    return home


def go(fn):
    return anyio.run(fn)


def test_first_message_gets_a_reply_and_streams(api):
    api.backend.script = [[block_text("Hi! "), block_text("You spent $60.00.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            r = await a.post(f"{api.sp}/threads", json={"shared": True, "text": "What did we spend?"})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["reply"]["reason"] == "first_message"
            turn = body["reply"]["turnId"]
            # Sam reads the shared thread, so she can follow the turn too.
            ev = await s.get(f"{api.sp}/turns/{turn}/events")
            lines = [json.loads(x) for x in ev.text.splitlines() if x.strip()]
            assert lines[-1]["response"]["status"] == "done"
            msgs = (await s.get(f"{api.sp}/threads/{body['thread']['id']}/messages")).json()["messages"]
            return [(m["authorKind"], m["text"]) for m in msgs]
    assert go(flow) == [("user", "What did we spend?"), ("piglet", "Hi! You spent $60.00.")]


def test_shared_thread_chatter_is_left_alone_until_mentioned(api):
    api.backend.script = [[block_text("Hello")], [block_text("Dining is $0.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": True, "text": "hi"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            quiet = (await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": "see you at 6"})).json()
            loud = (await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": "@piglet dining?"})).json()
            await api.runner.wait_idle()
            # The thread peek asks for how a conversation opened.
            first = (await s.get(f"{api.sp}/threads/{tid}/messages?from=start&limit=2")).json()["messages"]
            assert [m["text"] for m in first] == ["hi", "Hello"]
            assert (await s.get(f"{api.sp}/threads/{tid}/messages?limit=x")).status_code == 400
            return quiet["reply"], loud["reply"]
    quiet, loud = go(flow)
    assert (quiet["reply"], quiet["reason"]) == (False, "classifier")
    assert (loud["reply"], loud["reason"]) == (True, "mention")
    assert api.classifier.calls == 1


def test_the_reply_classifier_counts_toward_the_daily_budget(api):
    """Each classifier call is added to the poster's usage, and once they're over today's budget
    Piglet stays quiet without asking the classifier."""
    api.backend.script = [[block_text("Hello")]]
    api.classifier.tokens = 300

    def used(user):
        row = api.db.execute("SELECT tokens FROM usage_daily WHERE user_id = ?", (user.id,)).fetchone()
        return row[0] if row else 0

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": True, "text": "hi"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            alex_before = used(api.alex)
            quiet = (await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": "see you at 6"})).json()
            assert (quiet["reply"]["reason"], used(api.sam), used(api.alex)) == ("classifier", 300, alex_before)
            api.db.execute("UPDATE usage_daily SET tokens = 2000000 WHERE user_id = ?", (api.sam.id,))
            api.db.commit()
            over = (await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": "ok"})).json()
            assert (over["reply"]["reply"], over["reply"]["reason"]) == (False, "over_budget")
    go(flow)
    assert api.classifier.calls == 1


def test_posting_is_rate_limited_per_person(api):
    from piglet.chat_routes import MESSAGES_PER_MINUTE
    api.backend.script = [[block_text("Hello")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": True, "text": "hi"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            codes = [(await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": f"n{i}"})).status_code
                     for i in range(MESSAGES_PER_MINUTE + 1)]
            other = (await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "me too"})).status_code
            new = (await s.post(f"{api.sp}/threads", json={"shared": True, "text": "hey"})).status_code
            return codes, other, new
    codes, other, new = go(flow)
    assert codes == [200] * MESSAGES_PER_MINUTE + [429] and other == 200 and new == 429
    assert api.classifier.calls == MESSAGES_PER_MINUTE + 1  # the refused one wasn't classified or saved
    n = api.db.execute("SELECT count(*) FROM messages WHERE author_user_id = ?", (api.sam.id,)).fetchone()[0]
    assert n == MESSAGES_PER_MINUTE


def test_private_threads_and_their_turns_are_invisible_to_others(api):
    api.backend.script = [[block_text("Your golf spend is $250.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            body = (await a.post(f"{api.sp}/threads", json={"shared": False, "text": "golf?"})).json()
            tid, turn = body["thread"]["id"], body["reply"]["turnId"]
            await api.runner.wait_idle()
            return [
                (await s.get(f"{api.sp}/threads/{tid}/messages")).status_code,
                (await s.post(f"{api.sp}/threads/{tid}/messages", json={"text": "hi"})).status_code,
                (await s.get(f"{api.sp}/turns/{turn}/events")).status_code,
                len((await s.get(f"{api.sp}/threads")).json()["threads"]),
                [e["kind"] for e in (await s.get(f"{api.sp}/log")).json()["entries"] if e["label"] != "welcome"],
                len((await a.get(f"{api.sp}/threads")).json()["threads"]),
            ]
    assert go(flow) == [404, 404, 404, 0, [], 1]


def test_attention_lists_only_proposals_you_can_decide(api):
    """A proposal in Alex's private conversation is in Alex's attention sheet and never Sam's."""
    cats = ids_by_key(api.db, api.sid)
    api.backend.script = [[block_tool("propose_piggy_banks", {"start_month": "2026-10", "piggy_banks": [{"piggy_bank_id": None, "name": "Golf", "emoji": None, "monthly_amount": 100, "category_ids": [cats["groceries"]], "new_categories": [], "leftover": "reset", "leftover_to": None}]})],
                          [block_text("Proposed.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": False, "text": "golf budget"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            mine = (await a.get(f"{api.sp}/attention")).json()["proposals"]
            theirs = (await s.get(f"{api.sp}/attention")).json()["proposals"]
            other = (await s.get("/app/api/spaces/sp_00000000000000000000000000/attention")).status_code
            return tid, mine, theirs, other
    tid, mine, theirs, other = go(flow)
    assert [(x["threadId"], x["shared"]) for x in mine] == [(tid, False)]
    assert theirs == [] and other in (403, 404)


def test_proposal_accept_through_the_api(api):
    cats = ids_by_key(api.db, api.sid)
    api.backend.script = [[block_tool("propose_piggy_banks", {"start_month": "2026-10", "piggy_banks": [{"piggy_bank_id": None, "name": "Groceries", "emoji": None, "monthly_amount": 800, "category_ids": [cats["groceries"]], "new_categories": [], "leftover": "reset", "leftover_to": None}]})],
                          [block_text("Proposed.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": True, "text": "groceries budget 800"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            msgs = (await s.get(f"{api.sp}/threads/{tid}/messages")).json()["messages"]
            card = next(p for p in msgs[-1]["parts"] if p["type"] == "proposal")
            waiting = {t["id"]: t["pendingProposals"] for t in (await s.get(f"{api.sp}/threads")).json()["threads"]}
            listed = (await s.get(f"{api.sp}/attention")).json()["proposals"]
            assert [(x["threadId"], x["proposal"]["proposalId"]) for x in listed] == [(tid, card["proposalId"])]
            # The same card the thread shows: the server's summary and its details, still pending.
            assert listed[0]["proposal"]["summary"] == card["summary"] and listed[0]["proposal"]["status"] == "pending"
            assert listed[0]["proposal"]["details"] == card["details"] and listed[0]["shared"] is True
            r = await s.post(f"{api.sp}/proposals/{card['proposalId']}/accept", json={})
            after = {t["id"]: t["pendingProposals"] for t in (await s.get(f"{api.sp}/threads")).json()["threads"]}
            assert (waiting[tid], after[tid]) == (1, 0)  # the home screen's "needs you" count
            assert (await a.get(f"{api.sp}/attention")).json()["proposals"] == []
            again = await a.post(f"{api.sp}/proposals/{card['proposalId']}/decline", json={})
            msgs = (await a.get(f"{api.sp}/threads/{tid}/messages")).json()["messages"]
            log = (await a.get(f"{api.sp}/log")).json()["entries"]
            return r.json(), again.status_code, next(p for p in msgs[-1]["parts"] if p["type"] == "proposal"), log
    accepted, again, card, log = go(flow)
    assert accepted["proposal"]["status"] == "accepted" and again == 400
    assert card["status"] == "accepted" and card["decidedBy"] == api.sam.id
    assert any(e["kind"] == "piglet_note" and e["text"].startswith("Sam accepted") for e in log)


def test_hub_filters_by_audience(api):
    async def flow():
        hub = Hub()
        _, qa = hub.subscribe(api.sid, api.alex.id)
        _, qs = hub.subscribe(api.sid, api.sam.id)
        _, qx = hub.subscribe("sp_other", api.alex.id)
        hub.publish(Audience(api.sid), {"n": 1})
        hub.publish(Audience(api.sid, api.alex.id), {"n": 2})
        drain = lambda q: [q.get_nowait()["n"] for _ in range(q.qsize())]  # noqa: E731
        return drain(qa), drain(qs), drain(qx)
    assert go(flow) == ([1, 2], [1], [])


def test_hub_caps_streams_per_person_without_evicting_others(api):
    async def flow():
        hub = Hub()
        _, sam = hub.subscribe(api.sid, api.sam.id)
        alex = [hub.subscribe(api.sid, api.alex.id)[1] for _ in range(MAX_PER_USER * 3)]
        hub.publish(Audience(api.sid), {"n": 1})
        ended = [q.get_nowait() for q in alex[:-MAX_PER_USER]]
        live = [q.get_nowait() for q in alex[-MAX_PER_USER:]]
        return sam.get_nowait(), set(map(str, ended)), live, hub.live_users(api.sid)
    sam, ended, live, users = go(flow)
    assert sam == {"n": 1}  # Alex's many streams never pushed Sam's out
    assert ended == {"None"} and live == [{"n": 1}] * MAX_PER_USER
    assert users == {api.alex.id, api.sam.id}


def test_hub_ends_a_stalled_stream_before_a_live_one(api):
    """Past the cap, a stream nobody is reading (its queue full) goes first, so a person's live
    tabs don't end each other and reconnect in a loop."""
    from piglet.chat import QUEUE_SIZE

    async def flow():
        hub = Hub()
        alex = [hub.subscribe(api.sid, api.alex.id)[1] for _ in range(MAX_PER_USER)]
        stalled = alex[3]
        for i in range(QUEUE_SIZE):
            stalled.put_nowait({"n": i})
        hub.subscribe(api.sid, api.alex.id)
        hub.publish(Audience(api.sid), {"n": "after"})
        return [q.get_nowait() for q in alex if q is not stalled], len(hub._subs)
    live, n = go(flow)
    assert live == [{"n": "after"}] * (MAX_PER_USER - 1) and n == MAX_PER_USER


def test_a_full_hub_ends_a_stream_of_whoever_has_the_most(api, monkeypatch):
    import piglet.chat as chat_mod
    monkeypatch.setattr(chat_mod, "MAX_SUBSCRIBERS", 4)

    async def flow():
        hub = Hub()
        _, sam = hub.subscribe(api.sid, api.sam.id)
        alex = [hub.subscribe(api.sid, api.alex.id)[1] for _ in range(3)]
        hub.subscribe("sp_other", api.sam.id)
        hub.publish(Audience(api.sid), {"n": 1})
        return sam.get_nowait(), alex[0].get_nowait()
    sam, first = go(flow)
    assert sam == {"n": 1} and first is None  # Alex's oldest went, not Sam's only stream


def test_mutations_need_origin(api):
    async def flow():
        async with api.client(api.alex) as a:
            bad = await a.post(f"{api.sp}/threads", json={"shared": True}, headers={"origin": "https://evil.test"})
            return bad.status_code
    assert go(flow) == 403


def test_without_an_api_key_chat_still_works_without_replies(home):
    s = Settings(data_dir=home.path.parent, db_path=home.path, gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="",
                 plaid_webhook_url_override=None, fake_plaid=True, public_base_url=BASE, google_client_id="gid")
    auth = WebAuth(s, "secret")
    app = build_app(Services(s, home.provider, home.box, auth, SyncWorker(home.path, home.provider, home.box), None))
    resp = Response()
    auth.open_session(home.db, home.alex.id, resp)
    cookie = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.session_cookie))
    name, _, value = cookie.split(";")[0].partition("=")

    async def flow():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, cookies={name: value},
                                      headers={"origin": BASE, "content-type": "application/json"}) as a:
            return (await a.post(f"/app/api/spaces/{home.sid}/threads", json={"shared": True, "text": "hi"})).json()
    body = go(flow)
    assert body["message"]["text"] == "hi" and body["reply"] == {"reply": False, "reason": "agent_disabled",
                                                                   "turnId": None}


def test_who_can_delete_a_conversation(api):
    """Your own conversations, and any shared one if you're an owner; someone else's private one
    doesn't exist for you. Deleting tells everyone's open app."""
    api.backend.script = [[block_text("Hi")], [block_text("Hi")], [block_text("Hi")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            new = lambda c, shared: c.post(f"{api.sp}/threads", json={"shared": shared, "text": "hi"})  # noqa: E731
            alex_shared = (await new(a, True)).json()["thread"]["id"]
            await api.runner.wait_idle()
            alex_private = (await new(a, False)).json()["thread"]["id"]
            await api.runner.wait_idle()
            sam_shared = (await new(s, True)).json()["thread"]["id"]
            await api.runner.wait_idle()
            _, sam_live = api.hub.subscribe(api.sid, api.sam.id)

            assert (await s.delete(f"{api.sp}/threads/{alex_shared}")).status_code == 403  # Sam's a member
            assert (await s.delete(f"{api.sp}/threads/{alex_private}")).status_code == 404
            assert (await a.delete(f"{api.sp}/threads/{sam_shared}")).status_code == 200  # Alex owns the space
            assert sam_live.get_nowait() == {"type": "thread-deleted", "threadId": sam_shared}
            assert (await a.delete(f"{api.sp}/threads/{alex_private}")).status_code == 200
            assert (await s.delete(f"{api.sp}/threads/{sam_shared}")).status_code == 404
            left = [t["id"] for t in (await a.get(f"{api.sp}/threads")).json()["threads"]]
            assert left == [alex_shared]
        rows = api.db.execute("SELECT count(*) FROM messages WHERE thread_id IN (?, ?)", (sam_shared, alex_private))
        assert rows.fetchone()[0] == 0
    go(flow)


def test_a_refused_delete_leaves_piglets_reply_running(api):
    """Permission comes first: a delete that's refused (or for a thread you can't see) cancels nothing."""
    cancelled = []
    api.backend.script = [[block_text("Hi")], [block_text("Hi")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            new = lambda shared: a.post(f"{api.sp}/threads", json={"shared": shared, "text": "hi"})  # noqa: E731
            alex_shared = (await new(True)).json()["thread"]["id"]
            await api.runner.wait_idle()
            alex_private = (await new(False)).json()["thread"]["id"]
            await api.runner.wait_idle()
            async def stop(tid):  # as if replying everywhere
                cancelled.append(tid)
            api.runner.stop = stop
            assert (await s.delete(f"{api.sp}/threads/{alex_private}")).status_code == 404
            assert (await s.delete(f"{api.sp}/threads/{alex_shared}")).status_code == 403
            assert (await s.delete(f"/app/api/spaces/sp_nope/threads/{alex_shared}")).status_code in (403, 404)
            assert cancelled == []
            assert (await a.delete(f"{api.sp}/threads/{alex_private}")).status_code == 200
            assert cancelled == [alex_private]
    go(flow)


def test_deleting_a_thread_stops_piglet_before_it_goes(api):
    """Piglet is mid-reply: the delete cancels the turn and waits for it to wind down, so it
    never saves into the deleted thread and its last event comes before "thread-deleted"."""
    import asyncio
    started = []

    async def slow(*, system, tools, messages, on_text, on_usage=None):
        await on_text("Let me look")
        started.append(True)
        await asyncio.Event().wait()  # never answers
    api.backend.turn = slow

    async def flow():
        async with api.client(api.alex) as a:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": False, "text": "hi"})).json()["thread"]["id"]
            while not started:
                await asyncio.sleep(0.01)
            _, live = api.hub.subscribe(api.sid, api.alex.id)
            assert (await a.delete(f"{api.sp}/threads/{tid}")).status_code == 200
            assert api.runner.active(tid) is None
            await api.runner.wait_idle()
            return tid, [e["type"] for e in (live.get_nowait() for _ in range(live.qsize()))]
    tid, events = go(flow)
    assert events[-2:] == ["turn-finished", "thread-deleted"]
    assert api.db.execute("SELECT count(*) FROM messages WHERE thread_id = ?", (tid,)).fetchone()[0] == 0


def test_a_private_decision_note_goes_live_only_to_its_audience(api):
    cats = ids_by_key(api.db, api.sid)
    api.backend.script = [[block_tool("propose_rule", {"match_kind": "merchant", "match_value": "Golf Shop",
                                                       "category_id": cats["shopping"]})], [block_text("Proposed.")]]

    async def flow():
        async with api.client(api.alex) as a:
            tid = (await a.post(f"{api.sp}/threads", json={"shared": False, "text": "golf is shopping"})).json()["thread"]["id"]
            await api.runner.wait_idle()
            msgs = (await a.get(f"{api.sp}/threads/{tid}/messages")).json()["messages"]
            card = next(p for p in msgs[-1]["parts"] if p["type"] == "proposal")
            _, alex_live = api.hub.subscribe(api.sid, api.alex.id)
            _, sam_live = api.hub.subscribe(api.sid, api.sam.id)
            assert (await a.post(f"{api.sp}/proposals/{card['proposalId']}/accept", json={})).status_code == 200
            drain = lambda q: [q.get_nowait() for _ in range(q.qsize())]  # noqa: E731
            return drain(alex_live), drain(sam_live)
    alex, sam = go(flow)
    assert sam == []
    [note] = [e["entry"] for e in alex if e["type"] == "log"]
    assert "Golf Shop" in note["text"] and note["shared"] is False
