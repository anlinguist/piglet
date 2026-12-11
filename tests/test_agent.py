from __future__ import annotations

import asyncio
import types

import anyio

from piglet import conversation as cv
from piglet.agent import Agent, TurnRequest, echo_content
from piglet.categories import ids_by_key
from piglet.chat import ChatRunner, Hub
from piglet.scope import Audience

from .conftest import FakeBackend, block_text, block_tool

NOW = 1_791_900_000  # 2026-10-13


def run(agent, req):
    events = []
    out = anyio.run(agent.run, req, events.append)
    return out, events


def test_turn_with_tool_call_saves_message_and_parts(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    m = cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="Groceries this month?")
    backend = FakeBackend(
        [block_text("Let me check."), block_tool("spending", {"date_from": "2026-10-01", "date_to": "2026-10-31",
                                                              "group_by": "category"})],
        [block_text("You've spent $60.00 on groceries.")])
    out, events = run(Agent(home.path, backend, clock=lambda: NOW), TurnRequest(t["id"], home.alex.id, m["id"]))
    types_ = [e["type"] for e in events]
    assert types_[:3] == ["text-delta", "tool-call-start", "tool-call-result"] and types_[-1] == "result"
    msg = home.db.execute("SELECT * FROM messages WHERE id = ?", (out["message_id"],)).fetchone()
    assert msg["author_kind"] == "piglet" and msg["in_reply_to"] == m["id"]
    assert msg["text"] == "Let me check.\n\nYou've spent $60.00 on groceries."
    used = home.db.execute("SELECT tokens FROM usage_daily WHERE user_id = ?", (home.alex.id,)).fetchone()[0]
    assert used == 240

    # Context: the shared thread names speakers and states its audience; private memories stay out.
    cv.remember(home.db, Audience(home.sid, home.alex.id), "Secret anniversary plan")
    cv.remember(home.db, Audience(home.sid), "Saving for Japan")
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.sam.id, text="And dining?")
    backend2 = FakeBackend([block_text("Dining is $0.")])
    run(Agent(home.path, backend2, clock=lambda: NOW), TurnRequest(t["id"], home.sam.id, None))
    sent = backend2.calls[0]["messages"]
    last = sent[-1]["content"]
    assert "[Sam]: And dining?" in last and "shared with everyone in the space" in last
    assert "Saving for Japan" in last and "Secret anniversary" not in last
    assert sent[0]["content"].endswith("[Alex]: Groceries this month?")
    assert sent[1] == {"role": "assistant", "content": "Let me check.\n\nYou've spent $60.00 on groceries."}


def test_proposal_cards_link_to_the_message(home):
    cats = ids_by_key(home.db, home.sid)
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="Budget dining at 600")
    backend = FakeBackend(
        [block_tool("propose_piggy_banks", {"start_month": "2026-11", "piggy_banks": [{"piggy_bank_id": None, "name": "Eating out", "emoji": None, "monthly_amount": 600, "category_ids": [cats["dining"]], "new_categories": [], "leftover": "reset", "leftover_to": None}]})],
        [block_text("I've proposed it; accept the card to apply.")])
    out, events = run(Agent(home.path, backend, clock=lambda: NOW), TurnRequest(t["id"], home.alex.id, None))
    card = next(e for e in events if e["type"] == "proposal")
    assert card["summary"].startswith("Piggy banks from November 2026:")
    # The app gets the structured card to draw; the model only sees the summary.
    assert [i["name"] for i in card["details"]["items"]] == ["Eating out"]
    assert '"card"' not in backend.calls[1]["messages"][-1]["content"][0]["content"]
    prop = home.db.execute("SELECT message_id, status FROM proposals WHERE id = ?", (card["proposalId"],)).fetchone()
    assert (prop["message_id"], prop["status"]) == (out["message_id"], "pending")


def test_show_cards_are_built_by_the_server_within_the_threads_scope(home):
    cats = ids_by_key(home.db, home.sid)
    t = cv.create_thread(home.db, home.sid, home.sam.id, shared=True)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.sam.id, text="What did we buy?")
    backend = FakeBackend(
        [block_tool("show_transactions", {"query": None, "date_from": "2026-10-01", "date_to": "2026-10-31",
                                          "category_id": None, "account_id": None, "min_amount": 10,
                                          "max_amount": None, "include_transfers": True, "limit": 500}),
         block_tool("show_spending", {"date_from": "2026-09-01", "date_to": "2026-10-31", "group_by": "month"}),
         block_tool("show_transactions", {"category_id": cats["groceries"], "include_transfers": True, "limit": 5})],
        [block_text("Mostly groceries.")])
    out, events = run(Agent(home.path, backend, clock=lambda: NOW), TurnRequest(t["id"], home.sam.id, None))
    cards = [e["card"] for e in events if e["type"] == "display"]
    assert [c["type"] for c in cards] == ["transactions", "spending", "transactions"]
    # Shared thread: only the joint account, even though Sam (who asked) has a private card.
    assert [(r["merchant"], r["amountMinor"], r["account"]) for r in cards[0]["rows"]] == [("Safeway", -6_000, "joint ••oint")]
    assert cards[0]["title"] == "Transactions $10.00 or more · Oct 1 – Oct 31, 2026"
    assert cards[1]["title"] == "Spending by month · Sep 1 – Oct 31, 2026"
    assert [(r["label"], r["spentMinor"]) for r in cards[1]["rows"]] == [("2026-10", 6_000)]
    assert cards[2]["title"] == "Groceries"
    # The model gets the rows (ids for proposals) and a note, never the card itself.
    result = backend.calls[1]["messages"][-1]["content"][0]
    assert '"display"' not in result["content"] and '"_rows"' not in result["content"]
    assert "Safeway" in result["content"] and "Don't list these again" in result["content"]
    # Saved: the cards replace the tool rows, in order.
    msg = home.db.execute("SELECT parts_json FROM messages WHERE id = ?", (out["message_id"],)).fetchone()
    import json
    parts = json.loads(msg["parts_json"])
    assert [p["type"] for p in parts] == ["display", "display", "display", "text"]
    assert parts[0]["card"] == cards[0]


def test_tool_errors_go_back_to_the_model(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="hi")
    backend = FakeBackend([block_tool("piggy_banks", {"month": "October"})], [block_text("Sorry.")])
    _, events = run(Agent(home.path, backend, clock=lambda: NOW), TurnRequest(t["id"], home.alex.id, None))
    assert any(e["type"] == "tool-call-error" and "YYYY-MM" in e["error"] for e in events)
    result = backend.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True


def test_model_failure_and_budget(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="hi")
    _, events = run(Agent(home.path, FakeBackend(RuntimeError("down")), clock=lambda: NOW),
                    TurnRequest(t["id"], home.alex.id, None))
    assert events[-1]["response"]["status"] == "error"
    backend = FakeBackend()
    _, events = run(Agent(home.path, backend, daily_token_budget=0, clock=lambda: NOW),
                    TurnRequest(t["id"], home.alex.id, None))
    assert backend.calls == [] and "limit" in events[-1]["response"]["message"]


class Stalls(FakeBackend):
    """The scripted calls, then one still streaming when the turn is cancelled: it has sent
    message_start (500 in, 1 out) and text, but no message_delta yet."""

    max_tokens = 16_000

    def __init__(self, *script):
        super().__init__(*script)
        self.stalled = None

    async def turn(self, *, on_usage=None, **kw):
        if self.script:
            return await super().turn(on_usage=on_usage, **kw)
        on_usage(types.SimpleNamespace(input_tokens=500, output_tokens=1))
        await kw["on_text"]("Looking at groceries")
        self.stalled.set()
        await asyncio.sleep(3600)


def _used(home, user):
    row = home.db.execute("SELECT tokens FROM usage_daily WHERE user_id = ?", (user.id,)).fetchone()
    return row[0] if row else 0


def test_a_cancelled_turn_still_counts_its_tokens(home):
    """Cancelling part way (the app's stop button, ChatRunner.cancel) counts the finished model
    calls, and the one in flight at its input plus all of max_tokens (its output isn't known yet),
    so the daily budget sees every turn."""
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="Groceries?")
    backend = Stalls([block_tool("spending", {"date_from": "2026-10-01", "date_to": "2026-10-31",
                                              "group_by": "category"})])

    async def flow(twice):
        runner = ChatRunner(Agent(home.path, backend, clock=lambda: NOW), Hub())
        backend.stalled = asyncio.Event()
        turn = runner.start(TurnRequest(t["id"], home.alex.id, None), Audience(home.sid, home.alex.id))
        await backend.stalled.wait()
        assert runner.cancel(turn.id)
        if twice:  # cancelled again while it winds down (deleting the conversation stops it too)
            await asyncio.sleep(0)
            turn._task.cancel()
        await runner.wait_idle()
    asyncio.run(flow(False))
    in_flight = 500 + 16_000
    assert _used(home, home.alex) == 120 + in_flight
    backend.script = []
    asyncio.run(flow(True))
    assert _used(home, home.alex) == 120 + 2 * in_flight
    assert home.db.execute("SELECT count(*) FROM messages WHERE author_kind = 'piglet'").fetchone()[0] == 0


def test_a_failed_model_call_counts_what_it_used(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="hi")

    class Fails(FakeBackend):
        async def turn(self, *, on_usage=None, **kw):
            on_usage(types.SimpleNamespace(input_tokens=300, output_tokens=1))
            raise RuntimeError("connection reset")
    fails = Fails()
    fails.max_tokens = 1_000
    _, events = run(Agent(home.path, fails, clock=lambda: NOW), TurnRequest(t["id"], home.alex.id, None))
    assert events[-1]["response"]["status"] == "error" and _used(home, home.alex) == 1_300


def test_a_failed_usage_write_never_replaces_the_turns_outcome(home, monkeypatch):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id, text="hi")
    agent = Agent(home.path, FakeBackend([block_text("Hello")]), clock=lambda: NOW)

    def broken(*a):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(agent, "_record_usage", broken)
    out, events = run(agent, TurnRequest(t["id"], home.alex.id, None))
    assert out["status"] == "done" and events[-1]["response"]["message"] == "Hello"


def test_echo_content_drops_declined_attempt():
    b = lambda t, **kw: types.SimpleNamespace(type=t, **kw)  # noqa: E731
    content = [b("thinking", thinking=""), b("text", text="Part"), b("tool_use", id="x"),
               b("fallback"), b("text", text="rest"), b("tool_use", id="y")]
    assert [x.type for x in echo_content(content)] == ["text", "text", "tool_use"]
    plain = [b("text", text="a")]
    assert echo_content(plain) == plain


def test_untitled_threads_take_the_first_message(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    cv.add_message(home.db, t, author_kind="user", author_user_id=home.alex.id,
                   text="@piglet how much did we spend on groceries and dining over the whole summer, roughly?")
    run(Agent(home.path, FakeBackend([block_text("About $900.")]), clock=lambda: NOW),
        TurnRequest(t["id"], home.alex.id, None))
    title = home.db.execute("SELECT title FROM threads WHERE id = ?", (t["id"],)).fetchone()[0]
    assert title.startswith("How much did we spend on groceries") and title.endswith("…") and len(title) <= 61
