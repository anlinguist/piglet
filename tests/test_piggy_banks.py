"""Piggy banks: amounts, moves, leftovers, purchases left out, removal, proposals, and the
migration from per-category budgets."""

from __future__ import annotations

import pytest

from piglet import conversation as cv
from piglet import piggy_banks, proposals
from piglet.categories import ids_by_key
from piglet.db import _migrations, connect, migrate
from piglet.scope import Audience, scope_for

from .conftest import make_piggy_bank, txn
from .test_agent_tools import tools_for
from .test_proactive import sync_more


def status(home, month="2026-10"):
    out = piggy_banks.status(home.db, scope_for(home.db, Audience(home.sid)), month)
    return {r["name"]: r for r in out["piggy_banks"]}, out


def dining(home, amount, date, merchant="Bistro", **kw):
    return sync_more(home, "joint", txn("joint", -amount, merchant=merchant, primary="FOOD_AND_DRINK", date=date, **kw))


def test_moves_rollover_and_going_over(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    out = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-08", category_ids=[cats["dining"]],
                          leftover="rollover", emoji="🍔")
    food = make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 50_000, "2026-08",
                           category_ids=[cats["groceries"]], leftover="put_toward", leftover_to="Credit card debt")
    dining(home, 10_000, "2026-08-10")   # August: $200 left, rolls over
    dining(home, 45_000, "2026-09-10")   # September: $300 + $200 - $450 = $50 left, rolls over
    banks, _ = status(home)
    eo = banks["Eating out"]
    assert (eo["carried_minor"], eo["available_minor"]) == (5_000, 35_000)
    # Groceries: $60 spent in October (the fixture's Safeway run); put_toward doesn't roll over.
    g = banks["Groceries"]
    assert (g["carried_minor"], g["spent_minor"], g["left_minor"], g["leftover_to"]) == \
        (0, 6_000, 44_000, "Credit card debt")

    # Over in October: red, and nothing comes out of November.
    dining(home, 40_000, "2026-10-08")
    assert status(home)[0]["Eating out"]["left_minor"] == -5_000
    assert status(home, "2026-11")[0]["Eating out"]["available_minor"] == 30_000

    # Cover it from Groceries for October only.
    piggy_banks.move(db, home.sid, home.sam.id, month="2026-10", from_id=food, to_id=out, amount_minor=6_000)
    banks, _ = status(home)
    assert (banks["Eating out"]["moved_minor"], banks["Eating out"]["left_minor"]) == (6_000, 1_000)
    assert banks["Groceries"]["available_minor"] == 44_000
    assert status(home, "2026-11")[0]["Groceries"]["moved_minor"] == 0
    # The detail view: October's purchases and the move that covered them.
    d = piggy_banks.detail(db, scope_for(db, Audience(home.sid)), out, "2026-10")
    assert [(p["merchant"], p["amount_minor"]) for p in d["purchases"]] == [("Bistro", -40_000)]
    assert [(m["other"], m["amount_minor"]) for m in d["moves"]] == [("Groceries", 6_000)]
    d = piggy_banks.detail(db, scope_for(db, Audience(home.sid)), food, "2026-10")
    assert [(m["other"], m["amount_minor"]) for m in d["moves"]] == [("Eating out", -6_000)]
    assert piggy_banks.detail(db, scope_for(db, Audience(home.sid)), out, "2026-07") is None
    with pytest.raises(piggy_banks.PiggyBankError):
        piggy_banks.move(db, home.sid, home.sam.id, month="2026-10", from_id=out, to_id=out, amount_minor=100)
    with pytest.raises(piggy_banks.PiggyBankError, match="exist in July"):
        piggy_banks.move(db, home.sid, home.sam.id, month="2026-07", from_id=food, to_id=out, amount_minor=100)


def test_leaving_a_purchase_out(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, category_ids=[cats["dining"]])
    dining(home, 12_000, "2026-10-09", merchant="Client dinner", id="p1", pending=True)
    tid = db.execute("SELECT id FROM transactions WHERE provider_txn_id = 'p1'").fetchone()["id"]
    assert status(home)[0]["Eating out"]["spent_minor"] == 12_000
    scope = scope_for(db, Audience(home.sid, home.alex.id))
    assert piggy_banks.set_excluded(db, scope, home.alex.id, [tid], True) == 1
    assert status(home)[0]["Eating out"]["spent_minor"] == 0
    # Still left out once it posts under a new id.
    dining(home, 12_000, "2026-10-10", merchant="Client dinner", id="p1-posted", pending_id="p1")
    assert status(home)[0]["Eating out"]["spent_minor"] == 0
    # Left-out purchases don't count as spending outside the piggy banks either.
    assert status(home)[1]["unassigned"] == [{"category_id": cats["groceries"], "category": "Groceries",
                                             "spent_minor": 6_000}]


def test_categories_can_be_shared_and_new_ones_are_created(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    a = make_piggy_bank(db, home.sid, home.alex.id, "Food", 80_000, category_ids=[cats["dining"], cats["groceries"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Fun", 20_000, category_ids=[cats["dining"]],
                        new_categories=[{"name": "Kids", "group": "needs"}])
    banks, _ = status(home)
    # Listing Dining for Fun shares it with Food rather than taking it.
    assert [(c["name"], c["shared"]) for c in banks["Food"]["categories"]] == [("Dining", True), ("Groceries", False)]
    assert [(c["name"], c["shared"]) for c in banks["Fun"]["categories"]] == [("Dining", True), ("Kids", False)]
    assert db.execute("SELECT grp FROM categories WHERE name = 'Kids'").fetchone()[0] == "needs"

    clean = lambda raw: piggy_banks.clean(db, home.sid, [raw], [100])  # noqa: E731
    base = {"piggy_bank_id": None, "name": "X", "emoji": None, "category_ids": [], "new_categories": [],
            "leftover": "reset", "leftover_to": None}
    with pytest.raises(piggy_banks.PiggyBankError, match="isn't spending"):
        clean({**base, "category_ids": [cats["income"]]})
    with pytest.raises(piggy_banks.PiggyBankError, match="leftover_to"):
        clean({**base, "leftover": "put_toward"})
    with pytest.raises(piggy_banks.PiggyBankError, match="already a piggy bank"):
        clean({**base, "piggy_bank_id": a, "name": "fun"})
    # One proposal can share a category between two new piggy banks.
    assert len(piggy_banks.clean(db, home.sid, [{**base, "category_ids": [cats["home"]]},
                                                {**base, "name": "Y", "category_ids": [cats["home"]]}], [1, 1])) == 2
    with pytest.raises(piggy_banks.PiggyBankError, match="not found"):
        clean({**base, "piggy_bank_id": "pig_01M4SR6ZWF3JBX1FANKB5NWJ5J"})


def test_removing_keeps_past_months(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    pig = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-09", category_ids=[cats["dining"]])
    other = make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 50_000, "2026-09", category_ids=[cats["groceries"]])
    piggy_banks.move(db, home.sid, home.alex.id, month="2026-10", from_id=other, to_id=pig, amount_minor=1_000)
    dining(home, 10_000, "2026-09-10")
    dining(home, 2_000, "2026-10-10")
    piggy_banks.remove(db, home.sid, home.sam.id, pig, "2026-10")
    assert status(home, "2026-09")[0]["Eating out"]["spent_minor"] == 10_000
    banks, out = status(home)
    assert list(banks) == ["Groceries"] and banks["Groceries"]["moved_minor"] == 0
    assert [(r["category"], r["spent_minor"]) for r in out["unassigned"]] == [("Dining", 2_000)]
    # The name is free again.
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 20_000, "2026-11", category_ids=[cats["dining"]])


def test_a_later_removal_can_be_brought_forward(home):
    """Removed from November (so October keeps it), then removed from October after all: the
    piggy bank still exists in October, so it can be found there, proposed and removed."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    pig = make_piggy_bank(db, home.sid, home.alex.id, "Card payoff", 40_000, "2026-09", category_ids=[cats["dining"]])
    piggy_banks.remove(db, home.sid, home.alex.id, pig, "2026-11")
    assert "Card payoff" in status(home, "2026-10")[0]
    assert piggy_banks.describe_remove(db, home.sid, pig, "2026-10").startswith("Remove the")
    piggy_banks.remove(db, home.sid, home.alex.id, pig, "2026-10")
    assert "Card payoff" not in status(home, "2026-10")[0]
    assert "Card payoff" in status(home, "2026-09")[0]
    # A month it's already gone from still can't be "removed" again.
    with pytest.raises(piggy_banks.PiggyBankError):
        piggy_banks.remove(db, home.sid, home.alex.id, pig, "2026-12")


def test_refunds_fill_a_piggy_bank_back_to_full_not_past_it(home):
    cats = ids_by_key(home.db, home.sid)
    make_piggy_bank(home.db, home.sid, home.alex.id, "Eating out", 30_000, category_ids=[cats["dining"]])
    dining(home, 10_000, "2026-10-05")
    sync_more(home, "joint", txn("joint", 50_000, merchant="Airline", primary="FOOD_AND_DRINK", date="2026-10-09"))
    eo = status(home)[0]["Eating out"]
    assert (eo["spent_minor"], eo["left_minor"]) == (0, 30_000)
    eo = status(home)[1]
    assert sum(p["left_minor"] for p in eo["piggy_banks"]) <= sum(p["available_minor"] for p in eo["piggy_banks"])


def test_proposals_apply_moves_and_left_out_purchases(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, shared)
    out = tools.dispatch("propose_piggy_banks", {"start_month": "2026-10", "piggy_banks": [
        {"piggy_bank_id": None, "name": "Groceries", "emoji": "🛒", "monthly_amount": 800,
         "category_ids": [cats["groceries"]], "new_categories": [], "leftover": "put_toward",
         "leftover_to": "Credit card debt"},
        {"piggy_bank_id": None, "name": "Fun", "emoji": None, "monthly_amount": 150.5, "category_ids": [cats["dining"]],
         "new_categories": [{"name": "Hobbies", "group": "wants"}], "leftover": "rollover", "leftover_to": None}]})
    assert out["summary"] == (
        "Piggy banks from October 2026:\n"
        "• New: Groceries, $800/month (Groceries); leftovers go toward Credit card debt\n"
        "• New: Fun, $150.50/month (Dining, Hobbies (new)); leftovers roll over")
    assert [(i["name"], i["new"], i["amount_minor"], i["categories"]) for i in out["card"]["items"]] == [
        ("Groceries", True, 80_000, ["Groceries"]), ("Fun", True, 15_050, ["Dining", "Hobbies"])]
    assert status(home)[0] == {}  # nothing until someone accepts
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    banks, _ = status(home)
    g, f = banks["Groceries"]["id"], banks["Fun"]["id"]
    note = db.execute("SELECT payload_json FROM log_entries WHERE label = 'piggy_banks'").fetchone()
    assert '"accepted_by": "Sam"' in note["payload_json"] and '"Credit card debt"' in note["payload_json"]
    # Changing one shows the amount it replaces.
    out = tools.dispatch("propose_piggy_banks", {"start_month": "2026-10", "piggy_banks": [
        {"piggy_bank_id": f, "name": "Fun", "monthly_amount": 200, "category_ids": [cats["dining"]],
         "new_categories": [], "leftover": "rollover", "leftover_to": ""}]})
    assert [(i["new"], i["amount_minor"], i["was_minor"]) for i in out["card"]["items"]] == [(False, 20_000, 15_050)]

    out = tools.dispatch("propose_piggy_move", {"month": "2026-10", "from_piggy_bank_id": f,
                                                "to_piggy_bank_id": g, "amount": 25})
    assert out["summary"] == "Move $25 from Fun to Groceries for October 2026"
    assert (out["card"]["from"], out["card"]["to"], out["card"]["amount_minor"]) == ("Fun", "Groceries", 2_500)
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    assert status(home)[0]["Groceries"]["available_minor"] == 82_500

    safeway = db.execute("SELECT id FROM transactions WHERE merchant_name = 'Safeway'").fetchone()["id"]
    out = tools.dispatch("propose_leave_out", {"transaction_ids": [safeway], "leave_out": True})
    assert out["summary"] == "Leave $60 at Safeway on 2026-10-03 out of piggy banks"
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    assert status(home)[0]["Groceries"]["spent_minor"] == 0
    found = tools.dispatch("transactions", {**dict.fromkeys(("date_from", "date_to", "category_id", "account_id",
                                                             "min_amount", "max_amount")),
                                            "query": "Safeway", "include_transfers": True, "limit": 5})
    assert [t["left_out_of_piggy_banks"] for t in found["transactions"]] == [True]

    out = tools.dispatch("propose_remove_piggy_bank", {"piggy_bank_id": f, "month": "2026-11"})
    assert out["summary"] == "Remove the Fun piggy bank from November 2026 on"
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    assert list(status(home, "2026-11")[0]) == ["Groceries"]

    # A proposal that no longer applies fails with a reason instead of half-applying.
    out = tools.dispatch("propose_piggy_move", {"month": "2026-10", "from_piggy_bank_id": g,
                                                "to_piggy_bank_id": f, "amount": 5})
    piggy_banks.remove(db, home.sid, home.alex.id, g, "2026-10")
    with pytest.raises(proposals.ProposalError, match="not found"):
        proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    seen = tools.dispatch("piggy_banks", {"month": "2026-10"})
    assert [p["name"] for p in seen["piggy_banks"]] == ["Fun"]


def test_budgets_become_piggy_banks(tmp_path):
    db = connect(tmp_path / "old.sqlite3")
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at INTEGER NOT NULL) STRICT")
    for version, name, sql in _migrations():
        if version < 6:
            db.executescript("BEGIN;\n" + sql + f"\nINSERT INTO schema_migrations VALUES ({version}, '{name}', 0);\nCOMMIT;")
    db.execute("INSERT INTO users (id, email, display_name, created_at) VALUES "
               "('usr_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'a@example.com', 'A', 0)")
    db.execute("INSERT INTO spaces (id, name, created_at) VALUES ('sp_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'S', 0)")
    db.execute("INSERT INTO categories (id, space_id, key, name, grp) VALUES "
               "('cat_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'sp_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'dining', 'Dining', 'wants')")
    for bid, month, amount in (("bud_01M4SR6ZWF3JBX1FANKB5NWJ5A", "2026-09", 100), ("bud_01M4SR6ZWF3JBX1FANKB5NWJ5B",
                                                                                 "2026-10", 200)):
        db.execute("INSERT INTO budgets (id, space_id, category_id, amount_minor, effective_from, created_by, "
                   "created_at) VALUES (?, 'sp_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'cat_01M4SR6ZWF3JBX1FANKB5NWJ5J', ?, ?, "
                   "'usr_01M4SR6ZWF3JBX1FANKB5NWJ5J', 0)", (bid, amount, month))
    assert migrate(db)[0] == "0006_piggy_banks.sql"
    pig = db.execute("SELECT * FROM piggy_banks").fetchone()
    assert (pig["id"], pig["name"]) == ("pig_01M4SR6ZWF3JBX1FANKB5NWJ5A", "Dining")
    assert [tuple(r) for r in db.execute("SELECT effective_from, amount_minor FROM piggy_bank_amounts "
                                         "ORDER BY effective_from")] == [("2026-09", 100), ("2026-10", 200)]
    assert db.execute("SELECT piggy_bank_id FROM piggy_bank_categories").fetchone()[0] == pig["id"]
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE name = 'budgets'").fetchone()[0] == 0


def test_purchases_in_a_shared_category_wait_to_be_sorted(home):
    """Shopping feeds the family's and Alex's piggy banks: each purchase counts nowhere until
    someone says which, the answer sticks through pending -> posted, and the same merchant is
    suggested next time."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    family = make_piggy_bank(db, home.sid, home.alex.id, "Family fun", 50_000, category_ids=[cats["shopping"]])
    alex = make_piggy_bank(db, home.sid, home.alex.id, "Alex fun", 20_000, category_ids=[cats["shopping"]])
    sync_more(home, "joint", txn("joint", -4_500, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-09", id="amz1", pending=True))
    banks, out = status(home)
    assert banks["Family fun"]["spent_minor"] == banks["Alex fun"]["spent_minor"] == 0
    assert out["to_sort"] == {"count": 1, "minor": 4_500}
    [p] = piggy_banks.to_sort(db, scope, "2026-10")
    assert ([o["name"] for o in p["options"]], p["suggested"], p["merchant"]) == (["Family fun", "Alex fun"], None, "Amazon")

    assert piggy_banks.sort(db, scope, home.sam.id, p["id"], alex) == (p["id"], "Alex fun")
    banks, out = status(home)
    assert (banks["Alex fun"]["spent_minor"], banks["Family fun"]["spent_minor"], out["to_sort"]["count"]) == (4_500, 0, 0)
    assert [x["merchant"] for x in piggy_banks.detail(db, scope, alex, "2026-10")["purchases"]] == ["Amazon"]
    assert piggy_banks.detail(db, scope, family, "2026-10")["purchases"] == []

    # Posting under a new id keeps the answer; the next Amazon purchase suggests Alex fun.
    from piglet.providers.base import RemovedTxn, SyncBatch
    from .test_proactive import conn_for
    cid = conn_for(home, "joint")
    item = home.db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    token = next(tok for tok, it in home.provider.items.items() if it.item_id == item)
    home.sync(cid, token, SyncBatch(added=[txn("joint", -4_500, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                                date="2026-10-10", id="amz1-posted", pending_id="amz1")],
                                    removed=[RemovedTxn("amz1", "joint")]))
    sync_more(home, "joint", txn("joint", -2_000, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-11", id="amz2"))
    assert status(home)[0]["Alex fun"]["spent_minor"] == 4_500
    [p2] = piggy_banks.to_sort(db, scope, "2026-10")
    assert (p2["amount_minor"], p2["suggested"]) == (-2_000, alex)

    # Once only one piggy bank in a month is fed by Shopping, its purchases go there without asking.
    piggy_banks.remove(db, home.sid, home.alex.id, alex, "2026-11")
    sync_more(home, "joint", txn("joint", -1_000, merchant="Target", primary="GENERAL_MERCHANDISE", date="2026-11-02"))
    assert status(home, "2026-11")[0]["Family fun"]["spent_minor"] == 1_000
    assert piggy_banks.to_sort(db, scope, "2026-11") == []


def test_the_sort_suggestion_reads_only_shared_budget_accounts(home):
    """Where a merchant's purchase went last time comes from the space's shared budget accounts,
    never from a member's private card, however recently that changed."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    family = make_piggy_bank(db, home.sid, home.alex.id, "Family fun", 50_000, category_ids=[cats["shopping"]])
    alex = make_piggy_bank(db, home.sid, home.alex.id, "Alex fun", 20_000, category_ids=[cats["shopping"]])
    sync_more(home, "s-card", txn("s-card", -3_000, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                  date="2026-10-08", id="sam-amz"))
    db.execute("UPDATE transactions SET piggy_bank_id = ?, updated_at = updated_at + 1000 "
               "WHERE provider_txn_id = 'sam-amz'", (family,))  # e.g. sorted while the card was shared
    db.commit()
    sync_more(home, "joint", txn("joint", -4_500, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-09", id="amz1"))
    [p] = piggy_banks.to_sort(db, scope, "2026-10")
    assert p["suggested"] is None  # Sam's private card says nothing
    piggy_banks.sort(db, scope, home.alex.id, p["id"], alex)
    sync_more(home, "joint", txn("joint", -2_000, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-10", id="amz2"))
    db.execute("UPDATE transactions SET updated_at = updated_at + 5000 WHERE provider_txn_id = 'sam-amz'")
    db.commit()
    [p2] = piggy_banks.to_sort(db, scope, "2026-10")
    assert p2["suggested"] == alex  # the shared purchase, though Sam's private one changed since


def test_piggy_banks_can_be_put_in_order(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    for name in ("Bills", "Groceries", "Mine", "Yours"):
        make_piggy_bank(db, home.sid, home.alex.id, name, 1_000)
    items = piggy_banks.clean(db, home.sid, [{"name": "Yours"}, {"name": "Mine"}], [1_000, 1_000])
    piggy_banks.save(db, home.sid, home.alex.id, items, "2026-10", in_order=True)
    assert list(status(home)[0]) == ["Yours", "Mine", "Bills", "Groceries"]


def test_any_purchase_can_be_sorted_into_any_piggy_bank(home):
    """An Amazon order that was really groceries: sorting it into Food wins over its category,
    and clearing it puts it back where its category says."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    food = make_piggy_bank(db, home.sid, home.alex.id, "Food", 80_000, category_ids=[cats["groceries"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Stuff", 20_000, category_ids=[cats["shopping"]])
    sync_more(home, "joint", txn("joint", -3_000, merchant="Amazon", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-09", id="amz"))
    tid = db.execute("SELECT id FROM transactions WHERE provider_txn_id = 'amz'").fetchone()[0]
    assert status(home)[0]["Stuff"]["spent_minor"] == 3_000

    assert piggy_banks.sort(db, scope, home.sam.id, tid, food) == (tid, "Food")
    banks, _ = status(home)
    assert (banks["Food"]["spent_minor"], banks["Stuff"]["spent_minor"]) == (9_000, 0)  # with the fixture's Safeway
    food_detail = piggy_banks.detail(db, scope, food, "2026-10")["purchases"]
    assert [(x["merchant"], bool(x["sorted"])) for x in food_detail] == [("Amazon", True), ("Safeway", False)]

    assert piggy_banks.sort(db, scope, home.sam.id, tid, None) == (tid, None)
    assert status(home)[0]["Stuff"]["spent_minor"] == 3_000


def test_a_purchase_counts_in_the_month_it_was_made_not_posted(home):
    """Dinner on September 30 that posts October 2 comes out of September's piggy bank, and its
    date is the 30th; the posted date is kept."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-09", category_ids=[cats["dining"]])
    dining(home, 5_000, "2026-10-02", id="late", authorized="2026-09-30")
    assert status(home, "2026-09")[0]["Eating out"]["spent_minor"] == 5_000
    assert status(home, "2026-10")[0]["Eating out"]["spent_minor"] == 0
    row = db.execute("SELECT date, posted_date FROM transactions WHERE provider_txn_id = 'late'").fetchone()
    assert tuple(row) == ("2026-09-30", "2026-10-02")


def test_changing_the_leftover_rule_keeps_past_months(home):
    """Switching Eating out from reset to rollover in October doesn't turn May-September into
    rollover months: October starts with its own amount, and each month keeps its rule."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-05", category_ids=[cats["dining"]])
    dining(home, 10_000, "2026-08-10")
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-10", category_ids=[cats["dining"]],
                    leftover="rollover")
    eo = status(home)[0]["Eating out"]
    assert (eo["carried_minor"], eo["available_minor"], eo["leftover"]) == (0, 30_000, "rollover")
    assert status(home, "2026-09")[0]["Eating out"]["leftover"] == "reset"
    aug = piggy_banks.recap(db, scope_for(db, Audience(home.sid)), "2026-08")
    assert (aug["rolled_over_minor"], aug["piggy_banks"][0]["leftover"]) == (0, "reset")

    # October's leftover rolls into November; back to reset from November, nothing rolls into December.
    dining(home, 5_000, "2026-10-08")
    assert status(home, "2026-11")[0]["Eating out"]["carried_minor"] == 25_000
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-11", category_ids=[cats["dining"]])
    assert status(home, "2026-11")[0]["Eating out"]["carried_minor"] == 25_000
    assert status(home, "2026-12")[0]["Eating out"]["carried_minor"] == 0
    assert piggy_banks.recap(db, scope_for(db, Audience(home.sid)), "2026-10")["rolled_over_minor"] == 25_000


def test_a_change_applies_to_amounts_already_scheduled_after_it(home):
    """An amount change is already set for December; switching to rollover with Groceries from
    November on reaches December too, and December keeps its own amount."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-10", category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 40_000, "2026-12", category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 35_000, "2026-11", category_ids=[cats["groceries"]],
                    leftover="rollover")
    seen = {}
    for month in ("2026-10", "2026-11", "2026-12"):
        eo = status(home, month)[0]["Eating out"]
        seen[month] = (eo["monthly_minor"], eo["leftover"],
                       [c["name"] for c in eo["categories"]])
    assert seen == {"2026-10": (30_000, "reset", ["Dining"]), "2026-11": (35_000, "rollover", ["Groceries"]),
                    "2026-12": (40_000, "rollover", ["Groceries"])}


def test_moving_a_category_keeps_past_months(home):
    """Dining moves from Eating out to Fun in October: September's dining stays Eating out's."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    eo = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-08", category_ids=[cats["dining"]])
    dining(home, 10_000, "2026-09-10")
    dining(home, 4_000, "2026-10-10", merchant="Diner")
    make_piggy_bank(db, home.sid, home.alex.id, "Fun", 20_000, "2026-10", category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 30_000, "2026-10")
    sep = status(home, "2026-09")[0]
    assert (sep["Eating out"]["spent_minor"], [c["name"] for c in sep["Eating out"]["categories"]]) == (10_000, ["Dining"])
    assert [p["merchant"] for p in piggy_banks.detail(db, scope, eo, "2026-09")["purchases"]] == ["Bistro"]
    oct_ = status(home)[0]
    assert (oct_["Eating out"]["spent_minor"], oct_["Eating out"]["categories"]) == (0, [])
    assert (oct_["Fun"]["spent_minor"], [c["name"] for c in oct_["Fun"]["categories"]]) == (4_000, ["Dining"])


def test_piggy_banks_keep_their_rule_and_categories_through_migration_0015(tmp_path):
    db = connect(tmp_path / "old.sqlite3")
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at INTEGER NOT NULL) STRICT")
    for version, name, sql in _migrations():
        if version < 15:
            db.executescript("BEGIN;\n" + sql + f"\nINSERT INTO schema_migrations VALUES ({version}, '{name}', 0);\nCOMMIT;")
    u, s, c, p = "usr_01M4SR6ZWF3JBX1FANKB5NWJ5J", "sp_01M4SR6ZWF3JBX1FANKB5NWJ5J", "cat_01M4SR6ZWF3JBX1FANKB5NWJ5J", \
        "pig_01M4SR6ZWF3JBX1FANKB5NWJ5J"
    db.execute("INSERT INTO users (id, email, display_name, created_at) VALUES (?, 'a@example.com', 'A', 0)", (u,))
    db.execute("INSERT INTO spaces (id, name, created_at) VALUES (?, 'S', 0)", (s,))
    db.execute("INSERT INTO categories (id, space_id, key, name, grp) VALUES (?, ?, 'dining', 'Dining', 'wants')", (c, s))
    db.execute("INSERT INTO piggy_banks (id, space_id, name, leftover, leftover_to, created_by, created_at) "
               "VALUES (?, ?, 'Fun', 'put_toward', 'Savings', ?, 0)", (p, s, u))
    db.execute("INSERT INTO piggy_bank_categories (category_id, piggy_bank_id, space_id) VALUES (?, ?, ?)", (c, p, s))
    for month in ("2026-08", "2026-10"):
        db.execute("INSERT INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, amount_minor, created_by, "
                   "created_at) VALUES (?, ?, ?, 100, ?, 0)", (p, s, month, u))
    assert "0015_piggy_bank_history.sql" in migrate(db)
    assert [tuple(r) for r in db.execute("SELECT effective_from, leftover, leftover_to, category_ids "
                                         "FROM piggy_bank_amounts ORDER BY effective_from")] == [
        ("2026-08", "put_toward", "Savings", f'["{c}"]'), ("2026-10", "put_toward", "Savings", f'["{c}"]')]


def test_a_refund_goes_back_where_its_purchase_was_sorted(home):
    """Dining feeds Family and Alex: a refund from Bistro goes back into Family, where the
    Bistro dinner was sorted. A refund nothing sorted matches is asked about like a purchase."""
    from piglet.proactive import sort_questions

    from .test_proactive import AT, age_connections
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    family = make_piggy_bank(db, home.sid, home.alex.id, "Family", 50_000, category_ids=[cats["dining"]])
    alex = make_piggy_bank(db, home.sid, home.alex.id, "Alex", 20_000, category_ids=[cats["dining"]])
    age_connections(db)
    dining(home, 20_000, "2026-10-06")
    [p] = piggy_banks.to_sort(db, scope, "2026-10")
    piggy_banks.sort(db, scope, home.sam.id, p["id"], family)
    assert status(home)[0]["Family"]["spent_minor"] == 20_000

    sync_more(home, "joint", txn("joint", 20_000, merchant="Bistro", primary="FOOD_AND_DRINK", date="2026-10-09"))
    banks, out = status(home)
    assert (banks["Family"]["spent_minor"], banks["Alex"]["spent_minor"], out["to_sort"]["count"]) == (0, 0, 0)
    assert piggy_banks.to_sort(db, scope, "2026-10") == []

    sync_more(home, "joint", txn("joint", 3_000, merchant="Cafe", primary="FOOD_AND_DRINK", date="2026-10-10"))
    [r] = piggy_banks.to_sort(db, scope, "2026-10")
    assert (r["merchant"], r["amount_minor"], status(home)[1]["to_sort"]["count"]) == ("Cafe", 3_000, 1)
    [e] = sort_questions(db, AT)
    text = db.execute("SELECT text FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone()[0]
    assert text == "Which piggy bank does the **$30 refund from Cafe** go back to?"
    piggy_banks.sort(db, scope, home.alex.id, r["id"], alex)
    assert piggy_banks.to_sort(db, scope, "2026-10") == []


def test_a_refund_in_a_category_one_piggy_bank_has_goes_to_that_piggy_bank(home):
    """Only a refund in a shared category looks for the purchase it refunds: a Target refund in
    Shopping (Stuff's alone) counts toward Stuff, not Family, where a Target dinner was sorted."""
    from .test_proactive import age_connections
    db, cats = home.db, ids_by_key(home.db, home.sid)
    scope = scope_for(db, Audience(home.sid))
    family = make_piggy_bank(db, home.sid, home.alex.id, "Family", 50_000, category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Alex", 20_000, category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Stuff", 30_000, category_ids=[cats["shopping"]])
    age_connections(db)
    sync_more(home, "joint", txn("joint", -5_000, merchant="Target", primary="FOOD_AND_DRINK", date="2026-10-06"),
              txn("joint", -8_000, merchant="Target", primary="GENERAL_MERCHANDISE", date="2026-10-06"))
    [p] = piggy_banks.to_sort(db, scope, "2026-10")
    piggy_banks.sort(db, scope, home.sam.id, p["id"], family)

    sync_more(home, "joint", txn("joint", 5_000, merchant="Target", primary="GENERAL_MERCHANDISE",
                                 date="2026-10-09", id="refund"))
    row = db.execute("SELECT piggy_bank_id FROM transactions WHERE provider_txn_id = 'refund'").fetchone()
    assert row["piggy_bank_id"] is None
    banks, out = status(home)
    assert (banks["Family"]["spent_minor"], banks["Stuff"]["spent_minor"], out["to_sort"]["count"]) == \
        (5_000, 3_000, 0)


def test_budget_by_account_splits_card_spending_from_bills_paid_from_checking(home):
    """budget_by_account: each piggy bank's spending by account, this month and in a usual month
    (the 3 months before), and each account's total, so Piglet can see what lands on a card."""
    from piglet.providers.base import SyncBatch
    from piglet.spaces import set_account_visibility
    from .conftest import acct
    db = home.db
    cats = ids_by_key(db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Food", 60_000, category_ids=[cats["groceries"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Home", 300_000, category_ids=[cats["rent_utilities"]])
    conn, tok = home.link(home.alex, "Harbor")
    home.sync(conn, tok, SyncBatch(accounts=[acct("visa", type="credit"), acct("checking")], added=[
        *[txn("visa", -30_000, merchant="Grocer", primary="FOOD_AND_DRINK", detailed="FOOD_AND_DRINK_GROCERIES",
              date=f"2026-{m:02d}-10") for m in (7, 8, 9, 10)],
        *[txn("checking", -200_000, merchant="Mortgage Co", primary="RENT_AND_UTILITIES",
              detailed="RENT_AND_UTILITIES_RENT", date=f"2026-{m:02d}-01") for m in (7, 8, 9)]]))
    for pid in ("visa", "checking"):
        set_account_visibility(db, home.account_id(pid), home.alex.id, "shared")
    thread = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    out = tools_for(home, thread).dispatch("budget_by_account", {"month": "2026-10"})
    food = next(p for p in out["piggy_banks"] if p["name"] == "Food")
    visa = next(a for a in food["by_account"] if a["type"] == "credit")
    assert (visa["this_month"], visa["usual_month"]) == ("300.00", "300.00")
    homes = next(p for p in out["piggy_banks"] if p["name"] == "Home")
    assert [(a["type"], a["usual_month"]) for a in homes["by_account"]] == [("depository", "2000.00")]
    assert out["usual_month_is_average_of"] == ["2026-07", "2026-08", "2026-09"]
    assert {a["type"] for a in out["account_totals"]} == {"credit", "depository"}


def test_a_split_purchase_counts_toward_each_piggy_bank_by_its_part(home):
    """splits.py: a $300 Costco run as $220 of Food and $80 of Home, everywhere piggy banks count."""
    from piglet import splits
    from piglet.providers.base import RemovedTxn, SyncBatch
    from .conftest import acct
    db = home.db
    cats = ids_by_key(db, home.sid)
    food = make_piggy_bank(db, home.sid, home.alex.id, "Food", 60_000, category_ids=[cats["groceries"]])
    homes = make_piggy_bank(db, home.sid, home.alex.id, "Home", 30_000, category_ids=[cats["home"]])
    conn = db.execute("SELECT c.id FROM connections c JOIN accounts a ON a.connection_id = c.id "
                      "WHERE a.provider_account_id = 'joint'").fetchone()[0]
    tok = next(t for t, it in home.provider.items.items() if it.institution_name == "Big Bank")
    home.sync(conn, tok, SyncBatch(accounts=[acct("joint"), acct("a-card", type="credit")], added=[
        txn("joint", -30_000, id="costco-p", merchant="Costco", primary="FOOD_AND_DRINK", detailed="FOOD_AND_DRINK_GROCERIES",
            date="2026-10-08", pending=True)]))
    tid = db.execute("SELECT id FROM transactions WHERE merchant_name = 'Costco'").fetchone()[0]
    space = scope_for(db, Audience(home.sid, home.alex.id))
    spent = lambda: {r["name"]: r["spent_minor"] for r in piggy_banks.status(db, space, "2026-10")["piggy_banks"]}  # noqa: E731
    assert spent() == {"Food": 36_000, "Home": 0}  # $60 Safeway + $300 Costco
    for bad, msg in (([{"piggy_bank_id": food, "amount_minor": 30_000}], "at least two"),
                     ([{"piggy_bank_id": food, "amount_minor": 20_000}, {"piggy_bank_id": homes, "amount_minor": 5_000}], "add up"),
                     ([{"piggy_bank_id": food, "amount_minor": 30_000}, {"piggy_bank_id": homes, "amount_minor": 0}], "more than zero")):
        with pytest.raises(piggy_banks.PiggyBankError, match=msg):
            splits.save(db, space, home.alex.id, tid, bad)
    splits.save(db, space, home.alex.id, tid, [{"piggy_bank_id": food, "amount_minor": 22_000},
                                               {"piggy_bank_id": homes, "amount_minor": 8_000}])
    assert spent() == {"Food": 28_000, "Home": 8_000}
    listed = piggy_banks.detail(db, space, homes, "2026-10")["purchases"]
    assert [(p["merchant"], p["amount_minor"], p.get("split")) for p in listed] == [("Costco", -8_000, True)]
    by = {e["name"]: [a["this_month_minor"] for a in e["accounts"]] for e in piggy_banks.by_account(db, space, "2026-10")["piggy_banks"]}
    assert by == {"Food": [28_000], "Home": [8_000]}
    # It posts with a $5 tip: the largest part takes it, and the parts follow the posted purchase.
    home.sync(conn, tok, SyncBatch(accounts=[acct("joint"), acct("a-card", type="credit")], added=[
        txn("joint", -30_500, id="costco", pending_id="costco-p", merchant="Costco", primary="FOOD_AND_DRINK",
            detailed="FOOD_AND_DRINK_GROCERIES", date="2026-10-08")], removed=[RemovedTxn("costco-p", "joint")]))
    posted = db.execute("SELECT id FROM transactions WHERE provider_txn_id = 'costco'").fetchone()[0]
    assert [(p["name"], p["amount_minor"]) for p in splits.parts(db, posted)] == [("Food", 22_500), ("Home", 8_000)]
    assert spent() == {"Food": 28_500, "Home": 8_000}
    # Ending the split puts it back by its category.
    splits.save(db, space, home.alex.id, posted, [])
    assert spent() == {"Food": 36_500, "Home": 0}
    # A private card's purchase can't be split (piggy banks don't count it), even by its owner.
    card = db.execute("SELECT id FROM transactions WHERE merchant_name = 'Golf Shop'").fetchone()[0]
    with pytest.raises(piggy_banks.PiggyBankError, match="not found"):
        splits.save(db, space, home.alex.id, card, [{"piggy_bank_id": food, "amount_minor": 1}])


def test_a_bill_paid_a_day_early_counts_in_the_month_it_is_for(home):
    """The mortgage is due on the 1st; November 1st is a Sunday, so it's paid on Friday, October
    30th. October's piggy bank counts one mortgage, and November's counts that one."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    house = make_piggy_bank(db, home.sid, home.alex.id, "Housing", 300_000, "2026-06", category_ids=[cats["loan_payments"]])
    paid = [txn("joint", -250_000, merchant="Home Lender", primary="LOAN_PAYMENTS", date=f"2026-{m:02d}-01")
            for m in range(6, 11)]
    sync_more(home, "joint", *paid, txn("joint", -250_000, merchant="Home Lender", primary="LOAN_PAYMENTS",
                                        date="2026-10-30", id="m-pending", pending=True))
    assert status(home)[0]["Housing"]["spent_minor"] == 250_000
    assert status(home, "2026-11")[0]["Housing"]["spent_minor"] == 250_000
    nov = piggy_banks.detail(db, scope_for(db, Audience(home.sid)), house, "2026-11")
    assert [(p["date"], p["budget_date"], p["pending"]) for p in nov["purchases"]] == [("2026-10-30", "2026-11-01", 1)]
    # Posted (dated the day it was made): still November's.
    from piglet.providers.base import RemovedTxn, SyncBatch
    from .test_proactive import conn_for
    cid = conn_for(home, "joint")
    item = db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    token = next(tok for tok, it in home.provider.items.items() if it.item_id == item)
    home.sync(cid, token, SyncBatch(added=[txn("joint", -250_000, merchant="Home Lender", primary="LOAN_PAYMENTS",
                                               date="2026-11-02", authorized="2026-10-30", id="m-posted",
                                               pending_id="m-pending")],
                                    removed=[RemovedTxn("m-pending", "joint")]))
    assert status(home)[0]["Housing"]["spent_minor"] == 250_000
    assert status(home, "2026-11")[0]["Housing"]["spent_minor"] == 250_000
    # A second payment a week before the month ends is an extra payment, not next month's.
    sync_more(home, "joint", txn("joint", -250_000, merchant="Home Lender", primary="LOAN_PAYMENTS", date="2026-09-24"))
    assert status(home, "2026-09")[0]["Housing"]["spent_minor"] == 500_000
