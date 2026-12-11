from __future__ import annotations

import pytest

from piglet import conversation as cv
from piglet import piggy_banks, proposals
from piglet.agent_tools import TOOLS, ToolError, TurnTools
from piglet.categories import ids_by_key
from piglet.scope import Audience, scope_for


def tools_for(home, thread):
    return TurnTools(home.db, scope_for(home.db, Audience.of_row(thread)), thread, "USD")


def merchants(out):
    return sorted(t["merchant"] for t in out["transactions"])


def test_schemas_are_strict_and_have_no_identity_fields():
    def props(node):
        if isinstance(node, dict):
            yield from node.get("properties", {})
            for v in node.values():
                yield from props(v)
        elif isinstance(node, list):
            for v in node:
                yield from props(v)
    for t in TOOLS:
        schema = t["input_schema"]
        # Strict: only tools that change things (proposals, memory), and not the big nested
        # proposals (the strict grammar for all tools together has a size limit; the server
        # validates everything). Lookups and tools with no input aren't strict.
        changes = t["name"].startswith("propose_") or t["name"] == "remember"
        loose = (not changes or not schema["properties"]
                 or t["name"] in ("propose_piggy_banks", "propose_automation", "propose_my_view", "propose_goal",
                                  "propose_adjustments", "propose_expected_money"))
        assert t["strict"] is not loose and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for prop in props(schema):
            assert not any(word in prop for word in ("user", "space", "shared", "visibility", "audience", "scope"))


def test_shared_thread_sees_only_shared_accounts(home):
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    mine = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    hers = cv.create_thread(home.db, home.sid, home.sam.id, shared=False)
    args = {"query": None, "date_from": None, "date_to": None, "category_id": None, "account_id": None,
            "min_amount": None, "max_amount": None, "include_transfers": True, "limit": 50}
    assert merchants(tools_for(home, shared).dispatch("transactions", args)) == ["Safeway"]
    assert merchants(tools_for(home, mine).dispatch("transactions", args)) == ["Golf Shop", "Safeway"]
    assert merchants(tools_for(home, hers).dispatch("transactions", args)) == ["Gift Store", "Safeway"]
    # Asking for an out-of-scope account by id finds nothing.
    leak = tools_for(home, shared).dispatch("transactions", {**args, "account_id": home.account_id("a-card")})
    assert leak["transactions"] == []
    accounts = tools_for(home, shared).dispatch("accounts", {})["accounts"]
    assert [a["name"] for a in accounts] == ["joint"]
    out = tools_for(home, mine).dispatch("spending", {"date_from": "2026-10-01", "date_to": "2026-10-31",
                                                      "group_by": "merchant"})
    assert {r["label"]: r["spent"] for r in out["rows"]} == {"Golf Shop": "250.00", "Safeway": "60.00"}


def test_amount_filters_and_bad_arguments(home):
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    base = {"query": None, "date_from": None, "date_to": None, "category_id": None, "account_id": None,
            "min_amount": 100, "max_amount": None, "include_transfers": True, "limit": 50}
    assert merchants(tools_for(home, t).dispatch("transactions", base)) == ["Golf Shop"]
    with pytest.raises(ToolError):
        tools_for(home, t).dispatch("transactions", {**base, "date_from": "October"})
    with pytest.raises(ToolError):
        tools_for(home, t).dispatch("transactions", {**base, "min_amount": "lots"})
    with pytest.raises(ToolError):
        tools_for(home, t).dispatch("delete_everything", {})


def test_proposals_respect_scope_and_apply_on_accept(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    golf = db.execute("SELECT id FROM transactions WHERE merchant_name = 'Golf Shop'").fetchone()["id"]
    safeway = db.execute("SELECT id FROM transactions WHERE merchant_name = 'Safeway'").fetchone()["id"]
    tools = tools_for(home, shared)
    # The private golf charge can't be proposed from the shared thread.
    with pytest.raises(ToolError, match="none of those"):
        tools.dispatch("propose_recategorize", {"transaction_ids": [golf], "category_id": cats["travel"]})
    out = tools.dispatch("propose_recategorize", {"transaction_ids": [safeway, golf], "category_id": cats["dining"]})
    assert out["summary"] == "Move 1 transaction to Dining" and out["skipped"] == 1
    # Nothing changed yet.
    assert db.execute("SELECT category_source FROM transactions WHERE id = ?", (safeway,)).fetchone()[0] == "provider"
    # Sam can accept (she reads the shared thread); then it's final.
    res = proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    assert (res["status"], res["result"]) == ("accepted", "1 updated")
    row = db.execute("SELECT category_id, category_source FROM transactions WHERE id = ?", (safeway,)).fetchone()
    assert (row["category_id"], row["category_source"]) == (cats["dining"], "agent")
    with pytest.raises(proposals.ProposalError, match="already accepted"):
        proposals.decide(db, out["proposal_id"], home.alex.id, accept=False)


def test_piggy_bank_proposal_posts_a_space_note(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    private = cv.create_thread(db, home.sid, home.alex.id, shared=False)
    out = tools_for(home, private).dispatch("propose_piggy_banks", {"start_month": "2026-11", "piggy_banks": [{"piggy_bank_id": None, "name": "Eating out", "emoji": None, "monthly_amount": 600, "category_ids": [cats["dining"]], "new_categories": [], "leftover": "reset", "leftover_to": None}]})
    summary = "Piggy banks from November 2026:\n• New: Eating out, $600/month (Dining)"
    assert out["summary"] == summary
    # Sam can't see Alex's private thread, so she can't see or decide its proposals.
    with pytest.raises(proposals.ProposalError, match="not found"):
        proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    notes = [e["text"] for e in cv.log(db, home.sid, home.sam.id) if e["kind"] == "piglet_note" and e["label"] != "welcome"]
    assert notes == ["Alex accepted: Piggy banks from November 2026:\n\n- New: Eating out, $600/month (Dining)"]
    assert piggy_banks.status(db, scope_for(db, Audience(home.sid)), "2026-10")["starts"] == "2026-11"


def test_remember_uses_the_thread_audience(home):
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    private = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    assert tools_for(home, shared).dispatch("remember", {"text": "Japan trip in May"})["visible_to"] == "the space"
    assert tools_for(home, private).dispatch("remember", {"text": "Surprise gift"})["visible_to"] == "only this person"
    assert [m["text"] for m in cv.memories_for(home.db, Audience(home.sid, home.sam.id))] == ["Japan trip in May"]


def test_remember_shows_what_it_saved_as_a_card(home):
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    out = tools_for(home, shared).dispatch("remember", {"text": "  Japan   trip in May "})
    # Built from the saved row (whitespace collapsed), not echoed from the model's arguments.
    assert out["display"] == {"type": "memory", "id": out["memory_id"], "text": "Japan trip in May", "shared": True}
    private = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    assert tools_for(home, private).dispatch("remember", {"text": "Surprise gift"})["display"]["shared"] is False


def test_overlapping_accepts_apply_once(home, monkeypatch):
    """Two members tap Accept at once: both read 'pending', only the first applies."""
    db = home.db
    cats = ids_by_key(db, home.sid)
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, shared)
    out = tools.dispatch("propose_piggy_banks", {"start_month": "2026-10", "piggy_banks": [
        {"piggy_bank_id": None, "name": n, "emoji": None, "monthly_amount": 100, "category_ids": [cats[c]],
         "new_categories": [], "leftover": "reset", "leftover_to": None} for n, c in (("Fun", "dining"), ("Food", "groceries"))]})
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    banks = {p["name"]: p["id"] for p in tools.dispatch("piggy_banks", {"month": "2026-10"})["piggy_banks"]}
    move = tools.dispatch("propose_piggy_move", {"month": "2026-10", "from_piggy_bank_id": banks["Fun"],
                                                 "to_piggy_bank_id": banks["Food"], "amount": 20})
    stale = proposals.get(db, move["proposal_id"], home.sam.id)
    proposals.decide(db, move["proposal_id"], home.alex.id, accept=True)
    monkeypatch.setattr(proposals, "get", lambda *a: stale)  # Sam's request read it before Alex's committed
    with pytest.raises(proposals.ProposalError, match="already accepted"):
        proposals.decide(db, move["proposal_id"], home.sam.id, accept=True)
    with pytest.raises(proposals.ProposalError, match="already accepted"):
        proposals.decide(db, move["proposal_id"], home.sam.id, accept=False)
    assert db.execute("SELECT count(*) FROM piggy_bank_moves").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM log_entries WHERE label = 'piggy_move'").fetchone()[0] == 1
    row = db.execute("SELECT status, decided_by FROM proposals WHERE id = ?", (move["proposal_id"],)).fetchone()
    assert tuple(row) == ("accepted", home.alex.id)


def test_recurring_card_follows_the_threads_scope(home):
    from piglet.providers.base import SyncBatch
    from .conftest import txn
    conn = home.db.execute("SELECT connection_id FROM accounts WHERE provider_account_id = 'joint'").fetchone()[0]
    token = list(home.provider.items)[0]
    home.sync(conn, token, SyncBatch(added=(
        [txn("joint", -1_549, merchant="Netflix", date=d) for d in ("2026-08-09", "2026-09-09", "2026-10-09")]
        + [txn("a-card", -2_500, merchant="Golf Club Dues", date=d) for d in ("2026-08-01", "2026-09-01", "2026-10-01")])))
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    mine = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    out = tools_for(home, shared).dispatch("show_recurring", {"include_stale": False})
    assert [r["merchant"] for r in out["recurring"]] == ["Netflix"]
    assert out["active_monthly_total"] == "15.49" and "_rows" not in out and "_monthly" not in out
    card = out["display"]
    assert (card["type"], card["monthlyMinor"], card["rows"][0]["next"]) == ("recurring", 1_549, "2026-11-09")
    mine_out = tools_for(home, mine).dispatch("recurring", {"include_stale": False})
    assert sorted(r["merchant"] for r in mine_out["recurring"]) == ["Golf Club Dues", "Netflix"]


def test_subscriptions_leave_out_loans_rent_and_utilities(home):
    from piglet.providers.base import SyncBatch
    from .conftest import txn
    conn = home.db.execute("SELECT connection_id FROM accounts WHERE provider_account_id = 'joint'").fetchone()[0]
    token = list(home.provider.items)[0]
    months = ("2026-08-03", "2026-09-03", "2026-10-03")
    home.sync(conn, token, SyncBatch(added=(
        [txn("joint", -1_549, merchant="Netflix", date=d) for d in months]
        + [txn("joint", -210_000, merchant="Mortgage Co", primary="LOAN_PAYMENTS", date=d) for d in months]
        + [txn("joint", -45_000, merchant="Auto Loan", primary="LOAN_PAYMENTS", date=d) for d in months])))
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    show = lambda kind: tools_for(home, shared).dispatch("show_recurring", {"include_stale": False, "kind": kind})  # noqa: E731
    subs, bills = show("subscriptions"), show("bills")
    assert [r["merchant"] for r in subs["recurring"]] == ["Netflix"] and subs["display"]["title"] == "Subscriptions"
    assert sorted(r["merchant"] for r in bills["recurring"]) == ["Auto Loan", "Mortgage Co"]
    assert len(show("all")["recurring"]) == 3


def test_tool_schemas_stay_under_the_union_limit():
    from piglet.agent_tools import MAX_UNION_PARAMS

    def unions(node):
        if isinstance(node, dict):
            return ("anyOf" in node or isinstance(node.get("type"), list)) + sum(unions(v) for v in node.values())
        if isinstance(node, list):
            return sum(unions(v) for v in node)
        return 0
    assert unions([t["input_schema"] for t in TOOLS if t["strict"]]) <= MAX_UNION_PARAMS


def test_strict_tools_stay_under_the_api_limit():
    import json

    from piglet.agent_tools import MAX_STRICT_TOOLS, STRICT_SCHEMA_BUDGET, TOOLS
    assert sum(t["strict"] for t in TOOLS) <= MAX_STRICT_TOOLS
    # The API compiles all strict schemas into one grammar and refuses every request when it's
    # too big; this budget is well under where that happened (about 5,900 characters).
    assert sum(len(json.dumps(t["input_schema"])) for t in TOOLS if t["strict"]) <= STRICT_SCHEMA_BUDGET


def test_piglet_lists_a_piggy_banks_purchases_as_the_piggy_bank_counts_them(home):
    """Shopping feeds Family and Alex fun: a purchase sorted into Alex fun isn't Family's, so
    listing Family's purchases adds up to what Family spent."""
    from piglet.scope import Audience, scope_for
    from .conftest import make_piggy_bank, txn
    from .test_proactive import sync_more
    from piglet.categories import ids_by_key
    cats = ids_by_key(home.db, home.sid)
    family = make_piggy_bank(home.db, home.sid, home.alex.id, "Family", 50_000, category_ids=[cats["shopping"]])
    alex = make_piggy_bank(home.db, home.sid, home.alex.id, "Alex fun", 20_000, category_ids=[cats["shopping"]])
    sync_more(home, "joint", txn("joint", -3_000, merchant="Target", date="2026-10-08", id="t1"),
              txn("joint", -1_000, merchant="Lego", date="2026-10-09", id="t2"))
    t1, t2 = (home.db.execute("SELECT id FROM transactions WHERE provider_txn_id = ?", (k,)).fetchone()[0] for k in ("t1", "t2"))
    piggy_banks.sort(home.db, scope_for(home.db, Audience(home.sid)), home.alex.id, t1, family)
    piggy_banks.sort(home.db, scope_for(home.db, Audience(home.sid)), home.alex.id, t2, alex)
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    out = tools_for(home, shared).dispatch("piggy_bank_purchases", {"piggy_bank_id": family, "month": "2026-10"})
    assert (out["spent"], [p["merchant"] for p in out["purchases"]]) == ("30.00", ["Target"])
    txns = tools_for(home, shared).dispatch("transactions", {"query": None, "date_from": None, "date_to": None,
                                                             "category_id": cats["shopping"], "account_id": None,
                                                             "min_amount": None, "max_amount": None,
                                                             "include_transfers": False})
    assert {t["merchant"]: t["piggy_bank"] for t in txns["transactions"]} == {"Target": "Family", "Lego": "Alex fun"}


def test_find_conversations_sees_only_what_this_conversation_may(home):
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True, title="Groceries plan")
    cv.add_message(home.db, shared, author_kind="user", author_user_id=home.alex.id, text="Costco or Safeway for bulk?")
    secret = cv.create_thread(home.db, home.sid, home.alex.id, shared=False, title="Gift for Sam")
    cv.add_message(home.db, secret, author_kind="user", author_user_id=home.alex.id, text="Costco has the espresso machine")
    here_shared = cv.create_thread(home.db, home.sid, home.sam.id, shared=True)
    here_private = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    found = lambda t: [c["title"] for c in tools_for(home, t).dispatch("find_conversations", {"query": "costco"})["conversations"]]  # noqa: E731
    assert found(here_shared) == ["Groceries plan"]                       # Alex's private one stays private
    assert sorted(found(here_private)) == ["Gift for Sam", "Groceries plan"]
    out = tools_for(home, here_shared).dispatch("find_conversations", {"query": "costco"})
    assert out["conversations"][0]["link"] == f"/app/?thread={shared['id']}"


def test_piglet_can_say_where_piggy_banks_were_changed(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    pig = lambda name, cat: {"piggy_bank_id": None, "name": name, "emoji": None, "monthly_amount": 100,  # noqa: E731
                             "category_ids": [cats[cat]], "new_categories": [], "leftover": "reset", "leftover_to": None}
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True, title="Our budget")
    out = tools_for(home, shared).dispatch("propose_piggy_banks", {"start_month": "2026-11", "piggy_banks": [pig("Eating out", "dining")]})
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    private = cv.create_thread(db, home.sid, home.alex.id, shared=False, title="Just mine")
    out = tools_for(home, private).dispatch("propose_piggy_banks", {"start_month": "2026-11", "piggy_banks": [pig("Treats", "shopping")]})
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    asking = cv.create_thread(db, home.sid, home.sam.id, shared=True)
    changed = tools_for(home, asking).dispatch("piggy_banks", {"month": "2026-11"})["changed_in"]
    assert [(c["conversation"], c["link"]) for c in changed] == [("Our budget", f"/app/?thread={shared['id']}")]
    assert "Eating out" in changed[0]["change"]
    # The search matches what was proposed in a conversation, not only what was said in it.
    assert [c["title"] for c in tools_for(home, asking).dispatch("find_conversations", {"query": "eating out"})["conversations"]] == ["Our budget"]
    assert tools_for(home, asking).dispatch("find_conversations", {"query": "treats"})["conversations"] == []
