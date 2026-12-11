"""The core rule: what Piglet can see is decided by who can read the output.

One test per row of the table in docs/plans/data-model.md, plus every query checked
against a world with one private account on each side.
"""

from __future__ import annotations

import pytest

from piglet import queries
from piglet.spaces import AccessError, create_user, set_account_visibility
from piglet.providers.base import (
    HoldingsBatch, ProviderHolding, ProviderLiability, ProviderSecurity, SyncBatch,
)
from piglet.scope import Audience, scope_for

from .conftest import acct, txn
from .test_chat_api import api  # noqa: F401  (the fixture)


SUBSCRIPTION_DAYS = ("2026-07-09", "2026-08-09", "2026-09-09")  # before the October the tests look at


@pytest.fixture
def linked(world):
    """Alex: joint checking and a mortgage (shared), a personal card (private), and a brokerage
    with a taxable account (shared) and an IRA (private). Sam: her own card (private).
    Each card and the mortgage has terms, and each spending account has a subscription."""
    a_conn, a_tok = world.link(world.alex, "Big Bank")
    world.provider.liabilities_for[a_tok] = (
        [acct("a-card", type="credit"), acct("mortgage", type="loan", current=5_000_000)],
        [ProviderLiability("a-card", "credit", 24.99, 3_500, "2026-11-05", 100_000, 20_000, "2026-10-05", {}),
         ProviderLiability("mortgage", "mortgage", 3.25, 210_000, "2026-11-01", None, 210_000, "2026-10-01", {})])
    world.sync(a_conn, a_tok, SyncBatch(
        accounts=[acct("joint"), acct("a-card", type="credit"), acct("mortgage", type="loan", current=5_000_000)],
        added=[txn("joint", -5_000, merchant="Safeway", primary="FOOD_AND_DRINK",
                   detailed="FOOD_AND_DRINK_GROCERIES"),
               txn("a-card", -12_000, merchant="Golf Shop"),
               *(txn("joint", -1_549, merchant="Netflix", date=d) for d in SUBSCRIPTION_DAYS),
               *(txn("a-card", -1_099, merchant="Spotify", date=d) for d in SUBSCRIPTION_DAYS)]))
    s_conn, s_tok = world.link(world.sam, "Card Co")
    world.provider.liabilities_for[s_tok] = (
        [acct("s-card", type="credit")],
        [ProviderLiability("s-card", "credit", 29.99, 4_000, "2026-11-10", 100_000, 30_000, "2026-10-10", {})])
    world.sync(s_conn, s_tok, SyncBatch(
        accounts=[acct("s-card", type="credit")],
        added=[txn("s-card", -30_000, merchant="Gift Store"),
               *(txn("s-card", -1_799, merchant="Hulu", date=d) for d in SUBSCRIPTION_DAYS)]))
    b_conn, b_tok = world.link(world.alex, "Brokerage", kind="investments")
    world.provider.holdings_for[b_tok] = HoldingsBatch(
        accounts=[acct("a-ira", type="investment", current=500_000), acct("taxable", type="investment", current=300_000)],
        securities=[ProviderSecurity("s-vti", "Total Market ETF", "VTI", "etf", 28_000, "USD")],
        holdings=[ProviderHolding("a-ira", "s-vti", "17.8", 28_000, 500_000, None, "USD"),
                  ProviderHolding("taxable", "s-vti", "10.7", 28_000, 300_000, None, "USD")])
    world.sync(b_conn, b_tok)
    for pid, user in (("a-card", world.alex), ("a-ira", world.alex), ("s-card", world.sam)):
        set_account_visibility(world.db, world.account_id(pid), user.id, "private")
    return world


SHARED = {"joint", "mortgage", "taxable"}


def names(rows, key="account"):
    return sorted({r[key] for r in rows})


def test_new_accounts_default_to_space(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("x")]))
    row = world.db.execute("SELECT visibility, visibility_owner_id FROM accounts").fetchone()
    assert (row["visibility"], row["visibility_owner_id"]) == ("shared", None)


def ids(w, pids):
    return {w.account_id(p) for p in pids}


def test_space_audience_sees_only_shared_accounts(linked):
    scope = scope_for(linked.db, Audience(linked.sid))
    assert scope.account_ids == ids(linked, SHARED)


def test_private_audience_adds_only_own_private_accounts(linked):
    w = linked
    alex = scope_for(w.db, Audience(w.sid, w.alex.id))
    sam = scope_for(w.db, Audience(w.sid, w.sam.id))
    assert alex.account_ids == ids(w, SHARED | {"a-card", "a-ira"})
    assert sam.account_ids == ids(w, SHARED | {"s-card"})


def test_non_member_gets_no_scope(linked):
    stranger = create_user(linked.db, "x@example.com", "X")
    with pytest.raises(AccessError):
        scope_for(linked.db, Audience(linked.sid, stranger.id))


def test_hidden_accounts_are_excluded(linked):
    linked.db.execute("UPDATE accounts SET hidden = 1 WHERE id = ?", (linked.account_id("joint"),))
    assert scope_for(linked.db, Audience(linked.sid)).account_ids == ids(linked, SHARED - {"joint"})


@pytest.mark.parametrize("who,expected,private", [
    (None, ["Safeway"], set()),
    ("alex", ["Golf Shop", "Safeway"], {"a-card", "a-ira"}),
    ("sam", ["Gift Store", "Safeway"], {"s-card"}),
])
def test_every_query_respects_scope(linked, who, expected, private):
    w = linked
    user_id = {None: None, "alex": w.alex.id, "sam": w.sam.id}[who]
    scope = scope_for(w.db, Audience(w.sid, user_id))
    period = dict(date_from="2026-10-01", date_to="2026-10-31")
    pids = {v: k for k, v in ((p, w.account_id(p)) for p in SHARED | {"a-card", "a-ira", "s-card"})}
    seen = lambda rows: {pids[r["account_id"]] for r in rows}  # noqa: E731

    assert names(queries.transactions(w.db, scope, date_from="2026-10-01"), "merchant_name") == expected
    assert sorted(r["label"] for r in queries.spending(w.db, scope, group_by="merchant", **period)) == expected
    assert {pids[r["id"]] for r in queries.accounts(w.db, scope)} == SHARED | private
    total = sum(r["spending_minor"] for r in queries.cash_flow(w.db, scope, **period))
    assert total == {None: 5_000, "alex": 17_000, "sam": 35_000}[who]
    by_month = queries.spending(w.db, scope, group_by="month", **period)
    assert [(r["label"], r["spent_minor"]) for r in by_month] == [("2026-10", total)]
    # Subscriptions, holdings and card and loan terms: exactly the accounts in scope, each of
    # which has some (a query that forgot the scope would show the other person's private ones).
    subs = queries.recurring(w.db, scope, include_stale=True)
    assert sorted(r["merchant_name"] for r in subs) == {
        None: ["Netflix"], "alex": ["Netflix", "Spotify"], "sam": ["Hulu", "Netflix"]}[who]
    assert seen(subs) == {"joint"} | private & {"a-card", "s-card"}
    assert seen(queries.holdings(w.db, scope)) == {"taxable"} | private & {"a-ira"}
    debts = queries.liabilities(w.db, scope)
    assert seen(debts) == {"mortgage"} | private & {"a-card", "s-card"}
    assert sorted(r["apr_percent"] for r in debts) == {None: [3.25], "alex": [3.25, 24.99], "sam": [3.25, 29.99]}[who]
    # Net worth reads only accounts in scope (each private card owes $1,000).
    [nw] = queries.net_worth(w.db, scope)
    assert (nw["cash_minor"], nw["investments_minor"], nw["owed_minor"]) == (
        100_000, 300_000 + (500_000 if who == "alex" else 0), 5_000_000 + (100_000 if who else 0))


def test_out_of_scope_account_filter_matches_nothing(linked):
    w = linked
    shared = scope_for(w.db, Audience(w.sid))
    assert queries.transactions(w.db, shared, account_id=w.account_id("a-card")) == []


def test_piggy_banks_count_only_shared_budget_accounts_in_every_view(linked):
    from piglet import piggy_banks
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    w = linked
    cats = ids_by_key(w.db, w.sid)
    make_piggy_bank(w.db, w.sid, w.alex.id, "Stuff", 50_000, category_ids=[cats["shopping"]])
    make_piggy_bank(w.db, w.sid, w.alex.id, "More stuff", 0, category_ids=[cats["shopping"]])  # shares Shopping
    # Both private card charges are Shopping, but neither is shared, so neither counts, and
    # neither shows up as spending outside the piggy banks either.
    for user_id in (None, w.alex.id, w.sam.id):
        status = piggy_banks.status(w.db, scope_for(w.db, Audience(w.sid, user_id)), "2026-10")
        assert [(r["name"], r["spent_minor"]) for r in status["piggy_banks"]] == [("Stuff", 0), ("More stuff", 0)]
        # Nothing to sort either: the private Shopping charges aren't the space's to sort.
        assert status["to_sort"]["count"] == 0
        assert piggy_banks.to_sort(w.db, scope_for(w.db, Audience(w.sid, user_id)), "2026-10") == []
        assert [(r["category"], r["spent_minor"]) for r in status["unassigned"]] == [("Groceries", 5_000)]
        pig = status["piggy_banks"][0]["id"]
        assert piggy_banks.detail(w.db, scope_for(w.db, Audience(w.sid, user_id)), pig, "2026-10")["purchases"] == []


def test_budget_by_account_counts_only_shared_budget_accounts_for_everyone(linked):
    """Where piggy bank spending happens, by account: the same shared budget accounts as the
    piggy banks, for every audience. A private card never shows, even to its owner privately."""
    from piglet import piggy_banks
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    w = linked
    cats = ids_by_key(w.db, w.sid)
    make_piggy_bank(w.db, w.sid, w.alex.id, "Food", 60_000, category_ids=[cats["groceries"]])
    views = [piggy_banks.by_account(w.db, scope_for(w.db, Audience(w.sid, u)), "2026-10") for u in (None, w.alex.id, w.sam.id)]
    assert views[0] == views[1] == views[2]
    out = views[0]
    assert [(e["name"], [(a["account_id"], a["this_month_minor"]) for a in e["accounts"]]) for e in out["piggy_banks"]] == [
        ("Food", [(w.account_id("joint"), 5_000)])]
    private = {w.account_id("a-card"), w.account_id("s-card")}
    assert not private & {a["account_id"] for e in out["piggy_banks"] for a in e["accounts"]}
    assert not private & {a["account_id"] for a in out["not_in_a_piggy_bank"]}


def test_only_the_linker_can_change_visibility(linked):
    w = linked
    with pytest.raises(AccessError):
        set_account_visibility(w.db, w.account_id("joint"), w.sam.id, "private")
    set_account_visibility(w.db, w.account_id("a-card"), w.alex.id, "shared")
    assert w.account_id("a-card") in scope_for(w.db, Audience(w.sid)).account_ids
    events = [r["event"] for r in w.db.execute("SELECT event FROM audit_events")]
    assert events.count("account_visibility_changed") == 4  # three in the fixture


def test_audience_can_read():
    shared, private = Audience("sp_1"), Audience("sp_1", "usr_a")
    assert shared.can_read("sp_1", "usr_b")
    assert private.can_read("sp_1", "usr_a")
    assert not private.can_read("sp_1", "usr_b")
    assert not shared.can_read("sp_2", "usr_a")


def test_piggy_bank_history_and_supersession(linked):
    from piglet import piggy_banks
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    w = linked
    cats = ids_by_key(w.db, w.sid)
    p1 = make_piggy_bank(w.db, w.sid, w.alex.id, "Groceries", 60_000, "2026-09", category_ids=[cats["groceries"]])
    make_piggy_bank(w.db, w.sid, w.sam.id, "Groceries", 80_000, "2026-10", category_ids=[cats["groceries"]])
    assert make_piggy_bank(w.db, w.sid, w.alex.id, "groceries", 70_000, "2026-09",
                           category_ids=[cats["groceries"]]) == p1
    scope = scope_for(w.db, Audience(w.sid))
    sep = piggy_banks.status(w.db, scope, "2026-09")["piggy_banks"]
    octo = piggy_banks.status(w.db, scope, "2026-10")["piggy_banks"]
    assert [(r["monthly_minor"], r["spent_minor"]) for r in sep] == [(70_000, 0)]
    assert [(r["monthly_minor"], r["spent_minor"], r["left_minor"]) for r in octo] == [(80_000, 5_000, 75_000)]
    assert piggy_banks.status(w.db, scope, "2026-08")["piggy_banks"] == []


def test_set_category_cannot_touch_out_of_scope_transactions(linked):
    from piglet import planning
    from piglet.categories import ids_by_key
    w = linked
    cats = ids_by_key(w.db, w.sid)
    golf = w.db.execute("SELECT id FROM transactions WHERE merchant_name = 'Golf Shop'").fetchone()["id"]
    # Sam can't recategorize Alex's private charge, even by id.
    sam = scope_for(w.db, Audience(w.sid, w.sam.id))
    assert planning.set_category(w.db, sam, w.sam.id, [golf], cats["travel"]) == 0
    alex = scope_for(w.db, Audience(w.sid, w.alex.id))
    assert planning.set_category(w.db, alex, w.alex.id, [golf, golf], cats["travel"]) == 1


def test_a_rule_accepted_in_a_private_thread_stays_private(home):
    """Its note names a merchant that may be on a private card: it goes to that person only."""
    from piglet import conversation as cv, proposals
    from piglet.categories import ids_by_key
    from .test_agent_tools import tools_for
    db = home.db
    mine = cv.create_thread(db, home.sid, home.alex.id, shared=False)
    out = tools_for(home, mine).dispatch("propose_rule", {"match_kind": "merchant", "match_value": "Golf Shop",
                                                          "category_id": ids_by_key(db, home.sid)["shopping"]})
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    notes = lambda who: [e["text"] for e in cv.log(db, home.sid, who.id)  # noqa: E731
                         if e["kind"] == "piglet_note" and e["label"] != "welcome"]
    assert notes(home.sam) == []
    assert notes(home.alex) == ["Alex accepted: Always categorize as Shopping when the merchant is “Golf Shop”"]
    # The same rule decided in a shared thread is for the space.
    ours = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    out = tools_for(home, ours).dispatch("propose_rule", {"match_kind": "merchant", "match_value": "Safeway",
                                                          "category_id": ids_by_key(db, home.sid)["groceries"]})
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    assert notes(home.sam) == ["Sam accepted: Always categorize as Groceries when the merchant is “Safeway”"]


def test_a_shared_log_entry_never_links_to_a_private_thread(home):
    from piglet import conversation as cv
    db = home.db
    alert = cv.add_log_entry(db, Audience(home.sid), kind="alert", text="$900 at Store")
    cv.create_thread(db, home.sid, home.alex.id, shared=False, seed_log_entry_id=alert)
    seen_by_sam = next(e for e in cv.log(db, home.sid, home.sam.id) if e["id"] == alert)
    assert seen_by_sam["thread_id"] is None  # no sign of Alex's private thread
    ours = cv.create_thread(db, home.sid, home.sam.id, shared=True, seed_log_entry_id=alert)
    assert db.execute("SELECT thread_id FROM log_entries WHERE id = ?", (alert,)).fetchone()[0] == ours["id"]
    # A private entry links to its owner's private thread as before.
    mine = cv.add_log_entry(db, Audience(home.sid, home.alex.id), kind="alert", text="Your card")
    t = cv.create_thread(db, home.sid, home.alex.id, shared=True, seed_log_entry_id=mine)
    assert db.execute("SELECT thread_id FROM log_entries WHERE id = ?", (mine,)).fetchone()[0] == t["id"]


def test_duplicate_link_check_never_confirms_someone_elses_private_account(linked):
    """The hints come from the client, so a member could forge them to probe for accounts:
    the check only compares against what the person linking can already see."""
    from piglet.sync import AlreadyLinked, LinkedAccountHint, link_connection
    w = linked
    probe = lambda user, pid: link_connection(  # noqa: E731
        w.db, w.provider, w.box, w.sid, user.id, "public-x", institution_id="ins_fake",
        accounts=[LinkedAccountHint(pid, pid[-4:])])
    with pytest.raises(AlreadyLinked, match="joint"):  # shared: everyone sees it already
        probe(w.sam, "joint")
    with pytest.raises(AlreadyLinked, match="a-card"):  # Alex's own private card
        probe(w.alex, "a-card")
    before = w.db.execute("SELECT count(*) FROM connections").fetchone()[0]
    probe(w.sam, "a-card")  # Alex's private card: not confirmed; Sam's link goes ahead
    w.db.execute("UPDATE accounts SET hidden = 1 WHERE id = ?", (w.account_id("joint"),))
    probe(w.sam, "joint")  # hidden by Alex: Sam can't see it either
    assert w.db.execute("SELECT count(*) FROM connections").fetchone()[0] == before + 2
    refused = w.db.execute("SELECT count(*) FROM audit_events WHERE event = 'connection_duplicate_refused'")
    assert refused.fetchone()[0] == 2


# --------------------------------------------------------------- demo spaces --
# A demo (demo.py) has a pretend partner, Jordan, with a private card. The visitor must never see
# it, two people's demos never see each other, and Jordan can never sign in.

# The card's mask is matched as a mask (a JSON string, or after "••" in text, raw or JSON-escaped):
# the demo's seeded amounts can include -5519 cents, which isn't the card.
JORDAN_ONLY = ("Silver Thread Jewelers", "Daily Grind Coffee", "Yoga Loft", "Juniper Rewards", "Juniper Card",
               '"5519"', r"\u20225519", "•5519")
READ_ARGS = {
    "accounts": {}, "categories": {}, "investments": {}, "debts": {}, "net_worth": {}, "automations": {},
    "transactions": {"query": None, "date_from": "2000-01-01", "date_to": "2100-01-01", "category_id": None,
                     "account_id": None, "min_amount": None, "max_amount": None, "include_transfers": True,
                     "limit": 500},
    "cash_flow": {"date_from": "2000-01-01", "date_to": "2100-01-01"},
    "recurring": {"include_stale": True, "kind": None},
    "find_conversations": {"query": "Jewelers"},
}


@pytest.fixture
def demos(db):
    from piglet import demo
    vic = create_user(db, "vic@example.com", "Vic")
    pat = create_user(db, "pat@example.com", "Pat")
    return db, vic, demo.get_or_create(db, vic)[0], pat, demo.get_or_create(db, pat)[0]


def _demo_reads(db, scope):
    """Everything every read tool and query returns for this scope, as text."""
    import json as _json
    from datetime import date as _date
    from piglet import piggy_banks
    from piglet.agent_tools import TurnTools
    tools = TurnTools(db, scope, None, "USD")
    out = [tools.dispatch(name, args) for name, args in READ_ARGS.items()]
    out += [tools.dispatch(name, {**READ_ARGS["transactions"]}) for name in ("show_transactions",)]
    for group in ("category", "merchant", "account", "member", "month"):
        out.append(tools.dispatch("show_spending", {"date_from": "2000-01-01", "date_to": "2100-01-01",
                                                    "group_by": group}))
    out.append(tools.dispatch("show_recurring", READ_ARGS["recurring"]))
    month = _date.today().strftime("%Y-%m")
    out.append(tools.dispatch("piggy_banks", {"month": month}))
    out.append(piggy_banks.to_sort(db, scope, month))
    out += [queries.accounts(db, scope), queries.transactions(db, scope, date_from="2000-01-01", limit=1000),
            queries.recurring(db, scope, include_stale=True)]
    return _json.dumps(out, default=lambda o: dict(o) if hasattr(o, "keys") else str(o))


def test_demo_visitor_never_sees_jordans_private_card(demos):
    db, vic, sid, _, _ = demos
    jordan = db.execute("SELECT u.id FROM users u JOIN memberships m ON m.user_id = u.id "
                        "WHERE m.space_id = ? AND u.stand_in = 1", (sid,)).fetchone()["id"]
    card = db.execute("SELECT id FROM accounts WHERE space_id = ? AND visibility = 'private'", (sid,)).fetchone()["id"]
    for aud in (Audience(sid), Audience(sid, vic.id)):
        scope = scope_for(db, aud)
        assert not scope.allows(card)
        seen = _demo_reads(db, scope)
        assert "Harbor Bank" in seen or "Everyday Visa" in seen  # the reads do return the shared data
        for word in JORDAN_ONLY:
            assert word not in seen, (aud, word)
    # Jordan's own view has it (it's private, not missing).
    assert scope_for(db, Audience(sid, jordan)).allows(card)
    # And nothing in the log mentions it.
    log = " ".join(r["text"] for r in db.execute("SELECT text FROM log_entries WHERE space_id = ?", (sid,)))
    assert not any(w in log for w in JORDAN_ONLY)


def test_two_demos_never_see_each_other(demos):
    db, vic, vic_sid, pat, pat_sid = demos
    assert vic_sid != pat_sid
    vic_scope, pat_scope = scope_for(db, Audience(vic_sid, vic.id)), scope_for(db, Audience(pat_sid, pat.id))
    assert vic_scope.account_ids.isdisjoint(pat_scope.account_ids) and vic_scope.account_ids
    with pytest.raises(AccessError):
        scope_for(db, Audience(pat_sid, vic.id))
    # Each Jordan is in their own demo only.
    rows = db.execute("SELECT m.user_id, m.space_id FROM memberships m JOIN users u ON u.id = m.user_id "
                      "WHERE u.stand_in = 1").fetchall()
    assert len(rows) == 2 and len({r["user_id"] for r in rows}) == 2 and {r["space_id"] for r in rows} == {vic_sid, pat_sid}


def test_a_demos_pretend_partner_can_never_sign_in(demos):
    from piglet.spaces import get_user, may_use_app
    from piglet.webauth import GoogleIdentity, resolve_login
    db, _, sid, _, _ = demos
    j = db.execute("SELECT u.* FROM users u JOIN memberships m ON m.user_id = u.id "
                   "WHERE m.space_id = ? AND u.stand_in = 1", (sid,)).fetchone()
    assert not may_use_app(db, get_user(db, j["id"]), frozenset({"*"}), demo=True)
    assert resolve_login(db, GoogleIdentity("g-j", j["email"], True, "Jordan", ""), frozenset({"*"}), demo=True) is None


def test_a_welcome_note_is_only_for_the_person_who_joined(home):
    """Someone who joins by invite gets a welcome note, private to them and written from the
    space's shared view: nobody else sees it, and it says nothing about anyone's private accounts."""
    from piglet import conversation as cv
    from piglet.spaces import accept_invites_for, invite
    db = home.db
    invite(db, home.sid, home.alex.id, "pat@example.com")
    pat = create_user(db, "pat@example.com", "Pat")
    accept_invites_for(db, pat)
    [note] = db.execute("SELECT * FROM log_entries WHERE label = 'welcome' AND audience_user_id = ?",
                        (pat.id,)).fetchall()
    assert (note["audience"], note["kind"], note["author_kind"]) == ("private", "piglet_note", "system")
    for other in (home.alex, home.sam):
        assert note["id"] not in [e["id"] for e in cv.log(db, home.sid, other.id)]
        assert not [e for e in cv.log(db, home.sid, other.id) if e["label"] == "welcome"
                    and e["audience_user_id"] != other.id]
    # Alex's joint account is shared; Alex's and Sam's cards are private and aren't counted or named.
    assert "1 account is shared here." in note["text"]
    for private in ("Golf", "Gift", "Card Co", "a-card", "s-card", "2 accounts", "3 accounts"):
        assert private not in note["text"]


def test_pending_proposals_count_only_threads_you_can_read(home):
    """The home screen's "things need you" count: a proposal in Sam's private conversation never
    counts for Alex, and an archived conversation's proposal counts for nobody."""
    import json
    from piglet import conversation as cv
    from piglet.db import transaction
    db = home.db

    def proposal_in(thread, replied=True):
        mid = cv.add_message(db, thread, author_kind="piglet", text="Here's a change.")["id"] if replied else None
        with transaction(db):
            db.execute("INSERT INTO proposals (id, space_id, thread_id, message_id, kind, payload_json, summary, "
                       "created_at) VALUES (?, ?, ?, ?, 'exclude', ?, 'Leave it out', 0)",
                       (f"prop_{thread['id'][3:]}{int(replied)}", home.sid, thread["id"], mid,
                        json.dumps({"transaction_ids": []})))
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    private = cv.create_thread(db, home.sid, home.sam.id, shared=False)
    old = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    for t in (shared, private, old):
        proposal_in(t)
    cv.update_thread(db, old["id"], home.alex.id, archived=True)
    assert cv.pending_proposals(db, home.sid, home.alex.id) == {shared["id"]: 1}
    assert cv.pending_proposals(db, home.sid, home.sam.id) == {shared["id"]: 1, private["id"]: 1}
    # A proposal whose reply was never saved (the server restarted mid-turn) has no card, so it
    # doesn't count, and the hourly sweep marks it failed instead of leaving it waiting.
    from piglet import retention
    proposal_in(shared, replied=False)
    assert cv.pending_proposals(db, home.sid, home.alex.id) == {shared["id"]: 1}
    assert retention.sweep(db, retention.ORPHAN_PROPOSAL_SECONDS + 1)["orphan_proposals"] == 1
    assert db.execute("SELECT status FROM proposals WHERE message_id IS NULL").fetchone()[0] == "failed"
    assert db.execute("SELECT count(*) FROM proposals WHERE status = 'pending'").fetchone()[0] == 3
    # The attention sheet lists exactly what the count counts, from the same rule.
    listed = {who.id: [(x["threadId"], x["proposal"]["proposalId"]) for x in cv.attention_proposals(db, home.sid, who.id)]
              for who in (home.alex, home.sam)}
    assert sorted(t for t, _ in listed[home.alex.id]) == [shared["id"]]
    assert sorted(t for t, _ in listed[home.sam.id]) == sorted([shared["id"], private["id"]])
    assert all(t != private["id"] for t, _ in listed[home.alex.id])  # Sam's private one never shows for Alex
    sam_private = next(x for x in cv.attention_proposals(db, home.sid, home.sam.id) if x["threadId"] == private["id"])
    assert sam_private["shared"] is False and sam_private["proposal"]["summary"] == "Leave it out"


# ------------------------------------------------------------ per-person views --

def _view_proposal(home, thread, requester):
    """A my_view proposal made in ``thread`` for ``requester``, with a reply to decide it on."""
    from datetime import date
    from piglet.agent_tools import TurnTools
    from piglet import conversation as cv
    db = home.db
    tools = TurnTools(db, scope_for(db, Audience.of_row(thread)), thread, "USD", requester_id=requester.id,
                      today=date(2026, 10, 19))
    out = tools.dispatch("propose_my_view", {"default_lens": "week", "piggy_banks": [], "pay_schedule": None})
    mid = cv.add_message(db, thread, author_kind="piglet", text="Here's your view.",
                         parts=[{"type": "proposal", "proposalId": out["proposal_id"], "summary": out["summary"],
                                 "status": "pending", "forUserId": requester.id}])["id"]
    db.execute("UPDATE proposals SET message_id = ? WHERE id = ?", (mid, out["proposal_id"]))
    db.commit()
    return out["proposal_id"]


def test_views_and_pay_schedules_are_each_persons_own(home):
    """Alex's views and pay schedule never show in Sam's piggy banks or Sam's my_view, and the
    view tools read only the person being replied to (no argument names anyone)."""
    from datetime import date
    from piglet import conversation as cv, piggy_banks, piggy_views
    from piglet.agent_tools import TurnTools
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    db, cats, today = home.db, ids_by_key(home.db, home.sid), date(2026, 10, 19)
    make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 62_000, category_ids=[cats["groceries"]])
    piggy_views.save(db, home.sid, home.alex.id, {"default": "pay_period", "items": [], "pay_schedule": {
        "cadence": "biweekly", "anchor": "2026-10-09", "second_day": None}})
    scope = scope_for(db, Audience(home.sid))
    st = piggy_banks.status(db, scope, "2026-10")
    assert piggy_views.apply(db, scope, home.alex.id, st, "mine", today)["view"]["lens"] == "pay_period"
    sams = piggy_views.apply(db, scope, home.sam.id, st, "mine", today)
    assert sams["view"] == {"requested": "mine", "saved": False, "lens": "month", "today": "2026-10-19",
                            "needs_pay_schedule": False}
    # Sam asking Piglet, in a shared thread or her own: her (empty) settings, never Alex's.
    for thread in (cv.create_thread(db, home.sid, home.sam.id, shared=True),
                   cv.create_thread(db, home.sid, home.sam.id, shared=False)):
        tools = TurnTools(db, scope_for(db, Audience.of_row(thread)), thread, "USD", requester_id=home.sam.id,
                          today=today)
        seen = tools.dispatch("my_view", {})
        assert seen["pay_schedule"] is None and seen["default_lens"] == "month"
    # A turn in Alex's private thread can't act for Sam (the requester must be in its audience).
    alex_private = cv.create_thread(db, home.sid, home.alex.id, shared=False)
    tools = TurnTools(db, scope_for(db, Audience.of_row(alex_private)), alex_private, "USD",
                      requester_id=home.sam.id, today=today)
    from piglet.agent_tools import ToolError
    with pytest.raises(ToolError):
        tools.dispatch("my_view", {})
    # Sam's accepted proposal changes only Sam's view.
    pid = _view_proposal(home, cv.create_thread(db, home.sid, home.sam.id, shared=True), home.sam)
    from piglet import proposals
    proposals.decide(db, pid, home.sam.id, accept=True)
    assert piggy_views.saved_views(db, home.sid, home.sam.id) == {"": "week"}
    assert piggy_views.saved_views(db, home.sid, home.alex.id) == {"": "pay_period"}
    assert piggy_views.pay_schedule(db, home.sam.id) is None


def test_piggy_bank_order_is_each_persons_own(home):
    """Alex arranging his home never reorders Sam's (or the space's, which Piglet lists by)."""
    from piglet import piggy_banks, piggy_views
    from piglet.categories import ids_by_key
    from .conftest import make_piggy_bank
    db, cats = home.db, ids_by_key(home.db, home.sid)
    g = make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 10_000, category_ids=[cats["groceries"]])
    e = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 10_000, category_ids=[cats["dining"]])
    piggy_views.save_order(db, home.sid, home.alex.id, [e, g], "2026-10")
    rows = piggy_banks.status(db, scope_for(db, Audience(home.sid)), "2026-10")["piggy_banks"]
    assert [r["id"] for r in rows] == [g, e]
    assert [r["id"] for r in piggy_views.in_order(db, home.sid, home.alex.id, rows)] == [e, g]
    assert [r["id"] for r in piggy_views.in_order(db, home.sid, home.sam.id, rows)] == [g, e]
    outsider = create_user(db, "kim@example.com", "Kim")
    with pytest.raises(AccessError):
        piggy_views.save_order(db, home.sid, outsider.id, [g, e], "2026-10")


def test_detected_paydays_come_only_from_accounts_in_scope(home):
    """Alex's paycheck lands on his private card: only his private conversations see it."""
    from datetime import date
    from piglet import piggy_views
    from .test_proactive import sync_more
    sync_more(home, "a-card", *(txn("a-card", 300_000, merchant="Acme Payroll", primary="INCOME", date=d)
                                for d in ("2026-08-14", "2026-08-28", "2026-09-11", "2026-09-25", "2026-10-09")))
    today = date(2026, 10, 19)
    found = lambda aud: [f["source"] for f in piggy_views.detect_paydays(home.db, scope_for(home.db, aud), today)]  # noqa: E731
    assert found(Audience(home.sid, home.alex.id)) == ["Acme Payroll"]
    assert found(Audience(home.sid)) == []
    assert found(Audience(home.sid, home.sam.id)) == []


def test_a_view_proposal_is_decided_only_by_its_owner_and_counts_only_for_them(api):
    """Anyone in a shared thread sees Alex's view proposal, but only Alex can accept or decline it
    (403 for Sam), and it needs only Alex: Sam's attention count and list leave it out."""
    import anyio
    from piglet import conversation as cv
    db = api.db
    shared = cv.create_thread(db, api.sid, api.alex.id, shared=True)
    pid = _view_proposal(api, shared, api.alex)
    private = cv.create_thread(db, api.sid, api.alex.id, shared=False)
    pid_private = _view_proposal(api, private, api.alex)
    assert cv.pending_proposals(db, api.sid, api.alex.id) == {shared["id"]: 1, private["id"]: 1}
    assert cv.pending_proposals(db, api.sid, api.sam.id) == {}
    assert [x["proposal"]["proposalId"] for x in cv.attention_proposals(db, api.sid, api.sam.id)] == []
    mine = {x["proposal"]["proposalId"]: x["proposal"] for x in cv.attention_proposals(db, api.sid, api.alex.id)}
    assert set(mine) == {pid, pid_private} and mine[pid]["forUserId"] == api.alex.id

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            msgs = (await s.get(f"{api.sp}/threads/{shared['id']}/messages")).json()
            out = [await s.post(f"{api.sp}/proposals/{pid}/accept", json={}),
                   await s.post(f"{api.sp}/proposals/{pid}/decline", json={}),
                   await s.post(f"{api.sp}/proposals/{pid_private}/accept", json={})]
            threads = (await s.get(f"{api.sp}/threads")).json()["threads"]
            out.append(await a.post(f"{api.sp}/proposals/{pid}/accept", json={}))
            return msgs, out, threads
    msgs, (sam_accept, sam_decline, sam_private, alex_accept), threads = anyio.run(flow)
    card = next(p for m in msgs["messages"] for p in m["parts"] if p.get("type") == "proposal")
    assert card["forUserId"] == api.alex.id and card["status"] == "pending"  # Sam sees it, marked as Alex's
    assert (sam_accept.status_code, sam_decline.status_code) == (403, 403)
    assert sam_private.status_code == 404  # Alex's private thread doesn't exist for Sam
    assert all(t["pendingProposals"] == 0 for t in threads)
    assert alex_accept.status_code == 200 and alex_accept.json()["proposal"]["status"] == "accepted"
    assert db.execute("SELECT lens FROM piggy_bank_views WHERE user_id = ?", (api.alex.id,)).fetchone()[0] == "week"
    assert db.execute("SELECT count(*) FROM piggy_bank_views WHERE user_id = ?", (api.sam.id,)).fetchone()[0] == 0


# ------------------------------------------------------------------- goals --
import json  # noqa: E402

from piglet import conversation as cv  # noqa: E402
from piglet.agent_tools import TurnTools  # noqa: E402

from .test_chat_api import go  # noqa: E402

# A goal on a private account is its owner's alone: never in the space's piggy banks for others,
# a shared conversation's tools, alerts or log entries others can read, or anyone else's attention.

def _private_goal(api):
    from datetime import timedelta

    from piglet import goals, piggy_views
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    card = api.account_id("a-card")
    for days, owed in ((40, 150_000), (0, 100_000)):
        db.execute("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, ?, ?) "
                   "ON CONFLICT DO UPDATE SET current_minor = excluded.current_minor",
                   (card, (today - timedelta(days=days)).isoformat(), owed))
    thread = cv.create_thread(db, api.sid, api.alex.id, shared=False)
    tools = TurnTools(db, scope_for(db, Audience.of_row(thread)), thread, "USD", today=today)
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "pay_down", "name": "Golf card payoff",
                                          "account_id": card, "target_amount": 0, "target_date": "",
                                          "count_existing": None})
    return db, today, card, thread, out


def test_a_private_goal_is_seen_only_by_its_owner(api):
    from piglet import goals, proactive, proposals
    db, today, card, thread, out = _private_goal(api)
    # Pending: only in Alex's attention.
    assert out["proposal_id"] not in str(cv.attention_proposals(db, api.sid, api.sam.id))
    proposals.decide(db, out["proposal_id"], api.alex.id, accept=True)
    gid = db.execute("SELECT id FROM piggy_banks WHERE kind = 'pay_down'").fetchone()[0]
    # Paid off: the alert is written for Alex alone.
    db.execute("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, ?, 0) "
               "ON CONFLICT DO UPDATE SET current_minor = 0", (card, today.isoformat()))
    import time
    alerts = proactive.goal_alerts(db, time.time())
    assert [a.audience for a in alerts] == [Audience(api.sid, api.alex.id)]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            return ((await a.get(f"{api.sp}/piggy-banks")).json(), (await s.get(f"{api.sp}/piggy-banks")).json(),
                    await s.get(f"{api.sp}/piggy-banks/{gid}"), (await s.get(f"{api.sp}/log")).json(),
                    await s.put(f"{api.sp}/piggy-banks/order", json={"ids": [gid]}))
    alexs, sams, detail, log, order = go(flow)
    assert gid in {p["id"] for p in alexs["piggy_banks"]}
    assert "Golf card payoff" not in json.dumps(sams) and detail.status_code == 404
    assert "Golf card payoff" not in json.dumps(log) and order.status_code == 400
    # Tools: a shared conversation (even Alex's) and Sam's private one see nothing of it.
    for th in (cv.create_thread(db, api.sid, api.alex.id, shared=True),
               cv.create_thread(db, api.sid, api.sam.id, shared=False)):
        t = TurnTools(db, scope_for(db, Audience.of_row(th)), th, "USD", today=today)
        assert t.dispatch("goals", {})["goals"] == []
        with pytest.raises(Exception, match="goal not found"):
            t.dispatch("propose_remove_goal", {"goal_id": gid})
    mine = TurnTools(db, scope_for(db, Audience.of_row(thread)), thread, "USD", today=today)
    assert [g["name"] for g in mine.dispatch("goals", {})["goals"]] == ["Golf card payoff"]
    # The space's log turns (weekly summary) don't see it either.
    assert goals.model_view(db, scope_for(db, Audience(api.sid)), today) == []


def test_a_space_goal_on_an_account_made_private_shows_only_to_its_owner(api):
    from piglet import goals, piggy_views
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    joint = api.account_id("joint")
    spec = goals.clean(db, scope_for(db, Audience(api.sid)), {"goal_id": None, "kind": "save", "name": "Trip",
                                                               "account_id": joint, "target_minor": 500_000,
                                                               "count_existing": True}, today)
    gid = goals.save(db, api.sid, api.alex.id, spec, today)

    async def sees(user):
        async with api.client(user) as c:
            return gid in {p["id"] for p in (await c.get(f"{api.sp}/piggy-banks")).json()["piggy_banks"]}
    assert go(lambda: sees(api.sam)) and go(lambda: sees(api.alex))
    set_account_visibility(db, joint, api.alex.id, "private")
    assert not go(lambda: sees(api.sam)) and go(lambda: sees(api.alex))
    set_account_visibility(db, joint, api.alex.id, "shared")
    assert go(lambda: sees(api.sam))


# -------------------------------------------------------------- goal pools --
# A private pool (someone's own private checking and savings), its balance and its goals are only
# ever computed for that person: never in anyone else's home, sheet, set-aside, tools, alerts,
# log, attention or shortfall line, and never in a shared conversation's tools.

def test_a_private_pool_and_its_goals_are_only_their_owners(api):
    import time
    from datetime import timedelta

    from piglet import goals, piggy_views, proactive, proposals
    from piglet.providers.base import SyncBatch

    from .conftest import acct
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    conn, tok = api.link(api.alex, "Solo Bank")
    api.sync(conn, tok, SyncBatch(accounts=[acct("a-save", name="Rainy Day", current=200_000)]))
    mine = api.account_id("a-save")
    set_account_visibility(db, mine, api.alex.id, "private")
    db.execute("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, ?, 200000) "
               "ON CONFLICT DO UPDATE SET current_minor = 200000", (mine, today.isoformat()))
    private_thread = cv.create_thread(db, api.sid, api.alex.id, shared=False)
    alexs = TurnTools(db, scope_for(db, Audience.of_row(private_thread)), private_thread, "USD", today=today)
    out = alexs.dispatch("propose_goal", {"goal_id": "", "kind": "save", "name": "Secret trip", "account_id": "",
                                          "target_amount": 3000, "target_date": (today + timedelta(days=200)).isoformat(),
                                          "count_existing": None, "pool": "personal", "start_with": 1500})
    proposals.decide(db, out["proposal_id"], api.alex.id, accept=True)
    gid = db.execute("SELECT id FROM piggy_banks WHERE name = 'Secret trip'").fetchone()[0]
    # A pending adjustment in Alex's private conversation: only in Alex's attention.
    pending = alexs.dispatch("propose_adjustments", {"changes": [
        {"action": "set_aside", "goal_id": gid, "to_goal_id": "", "piggy_bank_id": "", "amount": 100, "target_date": ""}]})
    reply = cv.add_message(db, private_thread, author_kind="piglet", text="Here's a plan.", parts=[
        {"type": "proposal", "proposalId": pending["proposal_id"], "summary": pending["summary"], "status": "pending",
         "details": pending["card"]}])
    db.execute("UPDATE proposals SET message_id = ? WHERE id = ?", (reply["id"], pending["proposal_id"]))
    assert pending["proposal_id"] in str(cv.attention_proposals(db, api.sid, api.alex.id))
    assert pending["proposal_id"] not in str(cv.attention_proposals(db, api.sid, api.sam.id))
    # Spending leaves Alex's own pool short: the line is Alex's alone.
    db.execute("UPDATE balance_snapshots SET current_minor = 90000 WHERE account_id = ? AND as_of_date = ?",
               (mine, today.isoformat()))

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            return ((await a.get(f"{api.sp}/piggy-banks")).json(), (await s.get(f"{api.sp}/piggy-banks")).json(),
                    await s.get(f"{api.sp}/piggy-banks/{gid}"),
                    await s.post(f"{api.sp}/piggy-banks/{gid}/set-aside", json={"amount_minor": 100, "take_back": True}),
                    (await s.get(f"{api.sp}/log")).json())
    alex_home, sam_home, detail, sam_set, sam_log = go(flow)
    assert [(p["key"], p["short_minor"]) for p in alex_home["pools"]] == [("mine", 60_000)]
    assert gid in {p["id"] for p in alex_home["piggy_banks"]}
    assert sam_home["pools"] == [] and "Secret trip" not in json.dumps(sam_home) and "Rainy Day" not in json.dumps(sam_home)
    assert detail.status_code == 404 and sam_set.status_code == 404
    assert goals.held(db, gid) == 150_000
    # Tools: a shared conversation (even Alex's) and Sam's private one see neither the goal nor the pool.
    for th in (cv.create_thread(db, api.sid, api.alex.id, shared=True),
               cv.create_thread(db, api.sid, api.sam.id, shared=False)):
        t = TurnTools(db, scope_for(db, Audience.of_row(th)), th, "USD", today=today)
        seen = t.dispatch("goals", {})
        assert "Secret trip" not in json.dumps(seen) and "Rainy Day" not in json.dumps(seen)
        assert all(p["pool"] == "joint" for p in seen["pools"])
        with pytest.raises(Exception, match="goal not found here"):
            t.dispatch("propose_adjustments", {"changes": [
                {"action": "take_back", "goal_id": gid, "to_goal_id": "", "piggy_bank_id": "", "amount": 1,
                 "target_date": ""}]})
    mine_seen = alexs.dispatch("goals", {})
    assert {p["pool"] for p in mine_seen["pools"]} == {"personal"} and mine_seen["pools"][0]["short"] == "600.00"
    # Reached: the alert is Alex's alone, and it's not in Sam's log.
    db.execute("UPDATE balance_snapshots SET current_minor = 500000 WHERE account_id = ?", (mine,))
    goals.set_aside(db, scope_for(db, Audience(api.sid, api.alex.id)), api.alex.id, gid, 150_000, today)
    alerts = [a for a in proactive.goal_alerts(db, time.time()) if a.title == "Goal reached"]
    assert [a.audience for a in alerts] == [Audience(api.sid, api.alex.id)]
    assert "Secret trip" not in json.dumps(go(lambda: _log(api, api.sam)))
    # Sam's own pool is Sam's: empty, and never Alex's.
    assert goals.pools_for(db, scope_for(db, Audience(api.sid, api.sam.id)), with_goals=False)[1].accounts == ()
    assert "Secret trip" not in json.dumps(sam_log)


async def _log(api, user):
    async with api.client(user) as c:
        return (await c.get(f"{api.sp}/log")).json()


# ------------------------------------------------------------- attachments --
# A file is visible exactly to its thread's audience, like its message; before it's sent, only to
# whoever uploaded it. Anyone else gets 404, as if it didn't exist.

def test_an_attached_file_is_visible_exactly_to_its_threads_audience(api):
    import anyio
    from piglet import attachments
    from piglet.spaces import create_space
    from .test_attachments import PNG
    db = api.db
    shared = cv.create_thread(db, api.sid, api.alex.id, shared=True)
    private = cv.create_thread(db, api.sid, api.alex.id, shared=False)

    def sent(thread):
        meta = api.files.save(db, api.sid, api.alex.id, "a.png", PNG)
        m = cv.add_message(db, thread, author_kind="user", author_user_id=api.alex.id, text="x")
        attachments.attach(db, thread, m["id"], api.alex.id, [meta["id"]])
        return meta["id"]
    in_shared, in_private = sent(shared), sent(private)
    unsent = api.files.save(db, api.sid, api.alex.id, "b.png", PNG)["id"]
    # Someone in another space (who has a space of their own to put in the path).
    outsider = create_user(db, "olive@example.com", "Olive")
    other_sp = create_space(db, "Olive's", outsider)

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s, api.client(outsider) as o:
            get = lambda c, sp, i: c.get(f"/app/api/spaces/{sp}/attachments/{i}")  # noqa: E731
            return {
                "alex": [(await get(a, api.sid, i)).status_code for i in (in_shared, in_private, unsent)],
                "sam": [(await get(s, api.sid, i)).status_code for i in (in_shared, in_private, unsent)],
                "outsider_in_space": (await get(o, api.sid, in_shared)).status_code,
                "outsider_own_path": (await get(o, other_sp, in_shared)).status_code,
                "sam_private_messages": (await s.get(f"{api.sp}/threads/{private['id']}/messages")).status_code,
            }
    out = anyio.run(flow)
    assert out["alex"] == [200, 200, 200]
    assert out["sam"] == [200, 404, 404]
    assert out["outsider_in_space"] == 404 and out["outsider_own_path"] == 404
    assert out["sam_private_messages"] == 404


def test_attaching_never_moves_a_file_into_a_wider_or_other_thread(api):
    """An upload binds once, to its uploader's own message; a sent file can't be re-sent elsewhere
    (from a private thread into a shared one), and someone else's upload can't be attached."""
    from piglet import attachments
    from .test_attachments import PNG
    db = api.db
    private = cv.create_thread(db, api.sid, api.alex.id, shared=False)
    shared = cv.create_thread(db, api.sid, api.alex.id, shared=True)
    meta = api.files.save(db, api.sid, api.alex.id, "a.png", PNG)
    m = cv.add_message(db, private, author_kind="user", author_user_id=api.alex.id, text="x")
    attachments.attach(db, private, m["id"], api.alex.id, [meta["id"]])
    m2 = cv.add_message(db, shared, author_kind="user", author_user_id=api.alex.id, text="y")
    with pytest.raises(attachments.AttachmentNotFound):
        attachments.attach(db, shared, m2["id"], api.alex.id, [meta["id"]])
    sams = api.files.save(db, api.sid, api.sam.id, "s.png", PNG)
    with pytest.raises(attachments.AttachmentNotFound):
        attachments.attach(db, shared, m2["id"], api.alex.id, [sams["id"]])
    assert db.execute("SELECT thread_id FROM attachments WHERE id = ?", (meta["id"],)).fetchone()[0] == private["id"]


def test_a_live_message_event_with_files_reaches_only_the_threads_audience(api):
    """The Hub filters by audience, so a private message's file names never reach anyone else."""
    import asyncio
    from .conftest import block_text
    from .test_attachments import PNG, upload
    private = cv.create_thread(api.db, api.sid, api.alex.id, shared=False)

    async def flow():
        _, alex_q = api.hub.subscribe(api.sid, api.alex.id)
        _, sam_q = api.hub.subscribe(api.sid, api.sam.id)
        async with api.client(api.alex) as a:
            meta = (await upload(a, api.sp, "secret.png", PNG)).json()
            api.classifier.reply = False
            api.backend.script = [[block_text("ok")]]
            await a.post(f"{api.sp}/threads/{private['id']}/messages", json={"text": "", "attachments": [meta["id"]]})
            await api.runner.wait_idle()
        drain = lambda q: [q.get_nowait() for _ in range(q.qsize())]  # noqa: E731
        await asyncio.sleep(0)
        return drain(alex_q), drain(sam_q)
    import anyio
    alex_events, sam_events = anyio.run(flow)
    assert any(e.get("type") == "message" and e["message"]["attachments"] for e in alex_events)
    assert not any("secret.png" in json.dumps(e) for e in sam_events)
