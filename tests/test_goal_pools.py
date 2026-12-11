"""Goals that set money aside from a pool (goals.py, adjustments.py): the pool math (free money,
shortfall and coverage, several goals on a pool), setting aside and taking back by hand (and the
endpoint), leftovers put toward a goal, Piglet's adjustments proposals, purging, the demo and
migrating a database that already has goals. Who sees what is in test_visibility.py."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from piglet import adjustments, goals, piggy_banks, piggy_views, proactive, proposals, purge
from piglet import conversation as cv
from piglet.categories import ids_by_key
from piglet.db import _migrations, connect, migrate
from piglet.goals import GoalError
from piglet.providers.base import SyncBatch
from piglet.scope import Audience, scope_for
from piglet.spaces import set_account_visibility

from .conftest import TODAY, acct, make_piggy_bank
from .test_agent_tools import tools_for
from .test_chat_api import api, go  # noqa: F401  (the fixture)
from .test_goals import saver, snap  # noqa: F401  (the fixture)

D = date.fromisoformat


def pool_goal(db, sid: str, actor_id: str, scope, today: date = TODAY, **raw) -> str:
    """A pool goal, the way an accepted proposal makes one."""
    spec = goals.clean(db, scope, {"goal_id": None, "kind": "save", "target_minor": 300_000, **raw}, today)
    return goals.save(db, sid, actor_id, spec, today)


def at_local(day: date, hour: int = 12, tz: str = "America/Denver") -> float:
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(tz)).timestamp()


@pytest.fixture
def pools(saver):
    """saver's space: the shared pool is Joint ($1,000) + Harbor Savings ($500) = $1,500; the Visa is
    a card (never in a pool) and Alex's card is private. Lisbon and Car draw on the shared pool."""
    db = saver.db
    saver.lisbon = pool_goal(db, saver.sid, saver.alex.id, saver.space, name="Lisbon trip",
                             target_date="2027-06-01")
    saver.car = pool_goal(db, saver.sid, saver.sam.id, saver.space, name="Car", target_minor=200_000)
    return saver


# ------------------------------------------------------------------ the math --

def test_the_pool_is_shared_checking_and_savings_counted_in_the_budget(pools):
    db = pools.db
    p = goals.pool(db, pools.sid, None)
    assert {a["name"] for a in p.accounts} == {"joint", "Harbor Savings"}  # not the Visa or anyone's private card
    assert (p.balance_minor, p.set_aside_minor, p.free_minor, p.short_minor) == (150_000, 0, 150_000, 0)
    # Left out of the budget, or hidden: not in the pool.
    db.execute("UPDATE accounts SET include_in_budget = 0 WHERE id = ?", (pools.savings,))
    assert goals.pool(db, pools.sid, None).balance_minor == 100_000
    db.execute("UPDATE accounts SET include_in_budget = 1, hidden = 1 WHERE id = ?", (pools.savings,))
    assert goals.pool(db, pools.sid, None).balance_minor == 100_000
    db.execute("UPDATE accounts SET hidden = 0 WHERE id = ?", (pools.savings,))
    # The latest balance counts.
    snap(db, pools.savings, "2026-10-13", 70_000)
    assert goals.pool(db, pools.sid, None).balance_minor == 170_000


def test_free_money_shortfall_and_coverage_with_several_goals(pools):
    db, alex, sam = pools.db, pools.alex_only, pools.sam_only
    after = goals.set_aside(db, alex, pools.alex.id, pools.lisbon, 60_000, TODAY)
    assert (after["set_aside_minor"], after["free_minor"], after["short_minor"]) == (60_000, 90_000, 0)
    goals.set_aside(db, sam, pools.sam.id, pools.car, 30_000, TODAY)  # anyone in the space, for the space's goal
    with pytest.raises(GoalError, match=r"that's more than is free: \$600 is free in the shared accounts"):
        goals.set_aside(db, alex, pools.alex.id, pools.lisbon, 60_001, TODAY)
    with pytest.raises(GoalError, match=r"Car holds \$300, so that's the most you can take back"):
        goals.set_aside(db, alex, pools.alex.id, pools.car, 30_001, TODAY, take_back=True)
    for bad in (0, -5, 1.5, True, "10", 10 ** 12):
        with pytest.raises(GoalError, match="amount must be more than zero"):
            goals.set_aside(db, alex, pools.alex.id, pools.lisbon, bad, TODAY)
    # Spending drops the pool below what's set aside: nothing shrinks; each goal is covered in proportion.
    snap(db, pools.account_id("joint"), TODAY, 20_000)
    p = goals.pool(db, pools.sid, None)
    assert (p.balance_minor, p.set_aside_minor, p.free_minor, p.short_minor) == (70_000, 90_000, -20_000, 20_000)
    assert (p.covered(pools.lisbon), p.covered(pools.car)) == (46_666, 23_333)
    assert p.held == {pools.lisbon: 60_000, pools.car: 30_000}
    e = goals.evaluate(db, goals.get(db, pools.space, pools.lisbon), TODAY)
    assert (e["progress_minor"], e["pool"]["covered_minor"], e["pool"]["short_minor"]) == (60_000, 46_666, 20_000)
    assert e["account_id"] is None and e["account"] == "the shared accounts"
    # Short: no new set-asides, but taking back is fine.
    with pytest.raises(GoalError, match=r"nothing is free in the shared accounts: the goals there hold \$200 more"):
        goals.set_aside(db, alex, pools.alex.id, pools.lisbon, 100, TODAY)
    goals.set_aside(db, alex, pools.alex.id, pools.lisbon, 20_000, TODAY, take_back=True)
    assert goals.pool(db, pools.sid, None).short_minor == 0
    # A removed goal's set-aside is free again.
    goals.remove(db, pools.space, pools.alex.id, pools.car, TODAY)
    assert goals.pool(db, pools.sid, None).set_aside_minor == 40_000
    kinds = [r[0] for r in db.execute("SELECT kind FROM goal_events ORDER BY id")]
    assert kinds == ["set_aside", "set_aside", "take_back"]
    assert db.execute("SELECT count(*) FROM audit_events WHERE event IN ('goal_set_aside', "
                      "'goal_take_back')").fetchone()[0] == 3


def test_a_pool_goal_evaluates_from_its_events(pools):
    db = pools.db
    g = goals.get(db, pools.space, pools.lisbon)
    db.execute("UPDATE piggy_banks SET start_date = '2026-07-01' WHERE id = ?", (g["id"],))
    for day, amount, kind in (("2026-07-02", 40_000, "set_aside"), ("2026-08-20", 30_000, "set_aside"),
                              ("2026-10-05", 10_000, "set_aside"), ("2026-10-10", -25_000, "take_back")):
        goals.record(db, g, kind, amount, pools.alex.id, D(day))
    g = goals.get(db, pools.space, pools.lisbon)
    e = goals.evaluate(db, g, TODAY, lens="week", history=True)
    assert (e["progress_minor"], e["total_minor"], e["remaining_minor"]) == (55_000, 300_000, 245_000)
    assert e["this_month_minor"] == -15_000 and e["note"] == "$150 more taken back than set aside this month"
    # One point a day since it began, each what it held then (the chart's steps).
    h = {p["date"]: p["progress_minor"] for p in e["history"]}
    assert (h["2026-07-01"], h["2026-07-02"], h["2026-08-19"], h["2026-08-20"], h["2026-10-12"]) == (
        0, 40_000, 40_000, 70_000, 55_000)
    # This week (Mon Oct 12): its share of what was remaining when it began; nothing set aside yet.
    assert e["period"]["lens"] == "week" and e["period"]["done_minor"] == 0
    assert e["pace"]["status"] == "behind"
    # The goals tool reports set-asides, not balances.
    [row] = [r for r in goals.model_view(db, pools.space, TODAY) if r["id"] == pools.lisbon]
    assert row["set_aside"] == "550.00" and row["covered"] is None and "balance" not in row
    assert row["measured_by"].startswith("money set aside from the shared accounts")


def test_propose_goal_draws_on_the_pool_by_default(pools):
    db = pools.db
    shared = tools_for(pools, cv.create_thread(db, pools.sid, pools.alex.id, shared=True))
    shared.today = TODAY
    args = {"goal_id": "", "kind": "save", "name": "Ski trip", "account_id": "", "target_amount": 2000,
            "target_date": "2027-02-01", "count_existing": None, "pool": "", "start_with": 200}
    out = shared.dispatch("propose_goal", args)
    assert out["summary"] == ("Save $2,000 for Ski trip by Feb 1, 2027, set aside from the shared accounts, starting "
                              "with $200: about $485 a month. Nothing moves between accounts.")
    # Your own accounts only in your private conversation; never more than what's free.
    with pytest.raises(Exception, match="can only be set up in your private conversation"):
        shared.dispatch("propose_goal", {**args, "pool": "personal"})
    with pytest.raises(Exception, match=r"can't start with \$1,600 set aside: \$1,500 is free"):
        shared.dispatch("propose_goal", {**args, "name": "Big", "target_amount": 5000, "start_with": 1600})
    # Accepted: the goal and its first set-aside, by the proposal.
    proposals.decide(db, out["proposal_id"], pools.sam.id, accept=True)
    g = db.execute("SELECT * FROM piggy_banks WHERE name = 'Ski trip'").fetchone()
    assert (g["account_id"], g["audience_user_id"]) == (None, None)
    assert [tuple(r) for r in db.execute("SELECT kind, amount_minor, actor FROM goal_events WHERE piggy_bank_id = ?",
                                         (g["id"],))] == [("set_aside", 20_000, f"proposal:{out['proposal_id']}")]
    # The single-account option still works (it's asked about first).
    acct_goal = shared.dispatch("propose_goal", {**args, "name": "Rainy day", "account_id": pools.savings,
                                                 "count_existing": True, "start_with": None, "target_amount": 3000})
    assert acct_goal["summary"].startswith("Save $3,000 for Rainy day by Feb 1, 2027 in Harbor Savings")


# ----------------------------------------------------------- the endpoint --

def test_people_set_aside_and_take_back_themselves(api):
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    joint = api.account_id("joint")
    snap(db, joint, today, 100_000)
    gid = pool_goal(db, api.sid, api.alex.id, scope_for(db, Audience(api.sid)), today, name="Lisbon trip")
    card = api.account_id("a-card")
    acct_goal = None
    snap(db, card, today, 50_000)
    spec = goals.clean(db, scope_for(db, Audience(api.sid, api.alex.id)), {"goal_id": None, "kind": "pay_down",
                                                                           "name": "Card", "account_id": card}, today)
    acct_goal = goals.save(db, api.sid, api.alex.id, spec, today)

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            url = f"{api.sp}/piggy-banks/{gid}/set-aside"
            ok = await a.post(url, json={"amount_minor": 40_000})
            back = await s.post(url, json={"amount_minor": 10_000, "take_back": True})  # Sam can: it's the space's
            too_much = await s.post(url, json={"amount_minor": 70_001})
            too_little = await a.post(url, json={"amount_minor": 0})
            not_int = await a.post(url, json={"amount_minor": "5"})
            bad_flag = await a.post(url, json={"amount_minor": 5, "take_back": "yes"})
            over_back = await a.post(url, json={"amount_minor": 30_001, "take_back": True})
            account_goal = await a.post(f"{api.sp}/piggy-banks/{acct_goal}/set-aside", json={"amount_minor": 100})
            no_origin = await a.post(url, json={"amount_minor": 100}, headers={"origin": "https://evil.example"})
            home = (await s.get(f"{api.sp}/piggy-banks")).json()
            return ok, back, too_much, too_little, not_int, bad_flag, over_back, account_goal, no_origin, home
    ok, back, too_much, too_little, not_int, bad_flag, over_back, account_goal, no_origin, home = go(flow)
    assert ok.status_code == 200 and ok.json()["pool"]["free_minor"] == 60_000
    assert ok.json()["goal"]["progress_minor"] == 40_000
    assert back.status_code == 200 and back.json()["goal"]["progress_minor"] == 30_000
    assert too_much.status_code == 400 and "$700 is free in the shared accounts" in too_much.json()["error"]
    assert (too_little.status_code, not_int.status_code, bad_flag.status_code) == (400, 400, 400)
    assert over_back.status_code == 400 and "holds $300" in over_back.json()["error"]
    assert account_goal.status_code == 400 and "nothing to set aside" in account_goal.json()["error"]
    assert no_origin.status_code == 403
    assert [p["key"] for p in home["pools"]] == ["shared"] and home["pools"][0]["set_aside_minor"] == 30_000
    who = [r["actor"] for r in db.execute("SELECT actor FROM goal_events ORDER BY id")]
    assert who == [api.alex.id, api.sam.id]


def test_home_reports_a_short_pool(api):
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    joint = api.account_id("joint")
    snap(db, joint, today, 100_000)
    gid = pool_goal(db, api.sid, api.alex.id, scope_for(db, Audience(api.sid)), today, name="Lisbon trip")
    goals.set_aside(db, scope_for(db, Audience(api.sid, api.alex.id)), api.alex.id, gid, 80_000, today)
    snap(db, joint, today, 32_000)

    async def flow():
        async with api.client(api.sam) as s:
            return (await s.get(f"{api.sp}/piggy-banks")).json()
    out = go(flow)
    [p] = out["pools"]
    assert (p["key"], p["set_aside_minor"], p["balance_minor"], p["short_minor"]) == ("shared", 80_000, 32_000, 48_000)
    tile = next(r for r in out["piggy_banks"] if r["id"] == gid)["goal"]
    assert tile["pool"]["covered_minor"] == 32_000 and tile["progress_minor"] == 80_000


# -------------------------------------------------------------- leftovers --

def test_leftovers_are_set_aside_for_a_goal_once_a_month(pools):
    db, cats = pools.db, ids_by_key(pools.db, pools.sid)
    items = piggy_banks.clean(db, pools.sid, [{"piggy_bank_id": None, "name": "Fun", "category_ids": [cats["entertainment"]],
                                                "leftover": "put_toward", "leftover_goal_id": pools.lisbon}], [50_000])
    assert (items[0].leftover_to, items[0].leftover_goal_id) == ("Lisbon trip", pools.lisbon)
    fun = piggy_banks.save(db, pools.sid, pools.alex.id, items, "2026-09")[0]
    st = piggy_banks.status(db, pools.space, "2026-09")["piggy_banks"][0]
    assert (st["leftover_to"], st["leftover_goal_id"]) == ("Lisbon trip", pools.lisbon)
    # Only the space's pool goals: not a private goal or one measured on an account.
    acct_goal = goals.save(db, pools.sid, pools.alex.id, goals.clean(db, pools.space, {
        "goal_id": None, "kind": "pay_down", "name": "Visa", "account_id": pools.visa}, TODAY), TODAY)
    with pytest.raises(piggy_banks.PiggyBankError, match="only go toward a savings goal set aside from the shared"):
        piggy_banks.clean(db, pools.sid, [{"name": "X", "leftover": "put_toward", "leftover_goal_id": acct_goal}], [1])
    # Most of the pool is set aside already: only $200 is free.
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 130_000, TODAY)
    before = at_local(D("2026-10-03"), 8)  # the recap's schedule: the 3rd from 9:00
    assert proactive.goal_leftovers(db, before) == []
    [e] = proactive.goal_leftovers(db, at_local(D("2026-10-03"), 10))
    assert e.audience == Audience(pools.sid) and e.push is False
    entry = db.execute("SELECT * FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone()
    assert entry["text"] == ("**Fun** had $500 left in September. $200 of it was free in your accounts, so that's set "
                             "aside for **Lisbon trip**.")
    assert [tuple(r) for r in db.execute("SELECT kind, amount_minor, actor FROM goal_events WHERE piggy_bank_id = ?",
                                         (pools.lisbon,))] == [("leftover", 20_000, f"leftover:{fun}")]
    # At most once per piggy bank and month, however often it runs.
    assert proactive.goal_leftovers(db, at_local(D("2026-10-04"))) == []
    # The recap leaves it to that note instead of saying "put it toward".
    [recap] = proactive.monthly_recaps(db, at_local(D("2026-10-04")))
    text = db.execute("SELECT text FROM log_entries WHERE id = ?", (recap.entry_id,)).fetchone()[0]
    assert "toward" not in text
    # Next month, the whole leftover fits.
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 130_000, TODAY, take_back=True)
    [e2] = proactive.goal_leftovers(db, at_local(D("2026-11-05")))
    assert "so it's set aside for **Lisbon trip**" in db.execute("SELECT text FROM log_entries WHERE id = ?",
                                                                  (e2.entry_id,)).fetchone()[0]
    assert goals.held(db, pools.lisbon) == 70_000


# ------------------------------------------------------------- adjustments --

def adjust(tools, *changes):
    return tools.dispatch("propose_adjustments", {"changes": [
        {"goal_id": "", "to_goal_id": "", "piggy_bank_id": "", "amount": None, "target_date": "", **c}
        for c in changes]})


def test_adjustments_are_checked_as_a_whole_and_applied_together(pools, frozen_today):
    db, cats = pools.db, ids_by_key(pools.db, pools.sid)
    groceries = make_piggy_bank(db, pools.sid, pools.alex.id, "Groceries", 60_000, category_ids=[cats["groceries"]])
    goals.set_aside(db, pools.alex_only, pools.alex.id, pools.lisbon, 50_000, TODAY)
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 80_000, TODAY)  # $200 free now
    thread = cv.create_thread(db, pools.sid, pools.alex.id, shared=True)
    tools = tools_for(pools, thread)
    tools.today = TODAY
    # $500 into Lisbon needs $300 more than is free, unless something gives it back.
    with pytest.raises(Exception, match=r"that sets aside \$500 more than it takes back, and \$200 is free"):
        adjust(tools, {"action": "set_aside", "goal_id": pools.lisbon, "amount": 500})
    out = adjust(tools,
                 {"action": "take_back", "goal_id": pools.car, "amount": 300},
                 {"action": "set_aside", "goal_id": pools.lisbon, "amount": 500},
                 {"action": "move", "goal_id": pools.car, "to_goal_id": pools.lisbon, "amount": 100},
                 {"action": "target", "goal_id": pools.lisbon, "amount": 3500, "target_date": "2027-08-01"},
                 {"action": "monthly_amount", "piggy_bank_id": groceries, "amount": 700})
    assert out["summary"] == (
        "Changes to your goals and piggy banks:\n"
        "• Take $300 back from Car\n"
        "• Set aside $500 for Lisbon trip\n"
        "• Move $100 from Car to Lisbon trip\n"
        "• Lisbon trip: $3,500 by Aug 1, 2027 (was $3,000 by Jun 1, 2027)\n"
        "• Groceries: $700 a month from October 2026 (was $600)\n"
        "Free in the shared accounts after this: $0. Nothing moves between accounts.")
    card = out["card"]
    assert [i["action"] for i in card["items"]] == ["take_back", "set_aside", "move", "target", "monthly_amount"]
    assert card["pools"] == [{"key": "shared", "free_after_minor": 0, "short_after_minor": 0}]
    # A take-back or move can't use more than the goal holds at that point in the list.
    with pytest.raises(Exception, match=r"Car holds \$500, so that's the most it can move"):
        adjust(tools, {"action": "take_back", "goal_id": pools.car, "amount": 300},
               {"action": "move", "goal_id": pools.car, "to_goal_id": pools.lisbon, "amount": 501})
    # Sam accepts: everything at once, each set-aside by the proposal; the note is the space's.
    _, note = proposals.decide_with_note(db, out["proposal_id"], pools.sam.id, accept=True)
    assert goals.held(db, pools.lisbon) == 50_000 + 50_000 + 10_000 and goals.held(db, pools.car) == 40_000
    actors = {r[0] for r in db.execute("SELECT actor FROM goal_events WHERE created_at >= 0 AND actor LIKE 'proposal:%'")}
    assert actors == {f"proposal:{out['proposal_id']}"}
    assert goals.get(db, pools.space, pools.lisbon)["target_minor"] == 350_000
    assert piggy_banks.status(db, pools.space, "2026-10")["piggy_banks"][0]["monthly_minor"] == 70_000
    entry = db.execute("SELECT * FROM log_entries WHERE id = ?", (note,)).fetchone()
    assert entry["audience"] == "shared" and json.loads(entry["payload_json"])["card"]["kind"] == "adjustments"


def test_adjustments_are_checked_again_and_apply_all_or_nothing(pools):
    db = pools.db
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 50_000, TODAY)
    tools = tools_for(pools, cv.create_thread(db, pools.sid, pools.alex.id, shared=True))
    tools.today = TODAY
    out = adjust(tools, {"action": "set_aside", "goal_id": pools.lisbon, "amount": 100},
                 {"action": "take_back", "goal_id": pools.car, "amount": 400})
    # Before anyone accepts, Sam takes some back by hand: the take-back no longer fits, so nothing applies.
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 20_000, TODAY, take_back=True)
    with pytest.raises(proposals.ProposalError, match=r"couldn't apply it: Car holds \$300"):
        proposals.decide(db, out["proposal_id"], pools.alex.id, accept=True)
    assert goals.held(db, pools.lisbon) == 0
    assert db.execute("SELECT status FROM proposals WHERE id = ?", (out["proposal_id"],)).fetchone()[0] == "failed"
    # Spending makes the pool short before it's accepted: a set-aside fails then too.
    out = adjust(tools, {"action": "set_aside", "goal_id": pools.lisbon, "amount": 100})
    snap(db, pools.account_id("joint"), TODAY, 0)
    snap(db, pools.savings, TODAY, 10_000)
    with pytest.raises(proposals.ProposalError, match="couldn't apply it: that sets aside"):
        proposals.decide(db, out["proposal_id"], pools.alex.id, accept=True)
    # ...but a rebalance that only gives back is fine while short.
    out = adjust(tools, {"action": "take_back", "goal_id": pools.car, "amount": 100})
    assert "still $0 short" not in out["summary"] and "(still $100 short)" in out["summary"]
    proposals.decide(db, out["proposal_id"], pools.alex.id, accept=True)
    assert goals.pool(db, pools.sid, None).short_minor == 10_000


def test_adjustments_validate_each_change(pools):
    db = pools.db
    tools = tools_for(pools, cv.create_thread(db, pools.sid, pools.alex.id, shared=True))
    tools.today = TODAY
    visa = goals.save(db, pools.sid, pools.alex.id, goals.clean(db, pools.space, {
        "goal_id": None, "kind": "pay_down", "name": "Visa", "account_id": pools.visa}, TODAY), TODAY)
    cases = [
        ([{"action": "set_aside", "goal_id": visa, "amount": 10}], "follows Visa ••visa's balance"),
        ([{"action": "move", "goal_id": pools.car, "to_goal_id": pools.car, "amount": 10}], "two different goals"),
        ([{"action": "take_back", "goal_id": pools.car, "amount": 0}], "amount must be more than zero"),
        ([{"action": "target", "goal_id": pools.car, "amount": 2000}], "that's Car's target already"),
        ([{"action": "target", "goal_id": pools.car, "target_date": "2020-01-01"}], "target_date must be after today"),
        ([{"action": "spend", "goal_id": pools.car}], "action must be"),
        ([{"action": "monthly_amount", "piggy_bank_id": pools.car, "amount": 10}], "piggy bank not found"),
        ([{"action": "set_aside", "goal_id": "pig_01M4SR6ZWF3JBX1FANKB5NWJ5J", "amount": 1}], "goal not found here"),
    ]
    for changes, msg in cases:
        with pytest.raises(Exception, match=msg):
            adjust(tools, *changes)
    with pytest.raises(Exception, match="at most 20 changes"):
        adjust(tools, *[{"action": "set_aside", "goal_id": pools.car, "amount": 1}] * 21)
    # A target change works on any goal; removing the date too.
    out = adjust(tools, {"action": "target", "goal_id": pools.lisbon, "target_date": "none"},
                 {"action": "target", "goal_id": visa, "amount": 100})
    assert "• Lisbon trip: $3,000, no date (was $3,000 by Jun 1, 2027)" in out["summary"]
    proposals.decide(db, out["proposal_id"], pools.sam.id, accept=True)
    assert goals.get(db, pools.space, pools.lisbon)["target_date"] is None


def test_private_goals_are_adjusted_only_in_their_owners_private_conversation(pools):
    db = pools.db
    conn, tok = pools.link(pools.alex, "Solo Bank")
    pools.sync(conn, tok, SyncBatch(accounts=[acct("a-save", name="My Savings", current=200_000)]))
    mine = pools.account_id("a-save")
    set_account_visibility(db, mine, pools.alex.id, "private")
    private_thread = cv.create_thread(db, pools.sid, pools.alex.id, shared=False)
    alexs = tools_for(pools, private_thread)
    alexs.today = TODAY
    out = alexs.dispatch("propose_goal", {"goal_id": "", "kind": "save", "name": "Surprise", "account_id": "",
                                          "target_amount": 1000, "target_date": "", "count_existing": None,
                                          "pool": "personal", "start_with": 300})
    assert out["summary"].endswith("from your own accounts, starting with $300. Nothing moves between accounts. "
                                   "Only you will see it.")
    _, note = proposals.decide_with_note(db, out["proposal_id"], pools.alex.id, accept=True)
    assert tuple(db.execute("SELECT audience, audience_user_id FROM log_entries WHERE id = ?", (note,)).fetchone()) == (
        "private", pools.alex.id)
    surprise = db.execute("SELECT id FROM piggy_banks WHERE name = 'Surprise'").fetchone()[0]
    assert goals.pool(db, pools.sid, pools.alex.id).free_minor == 170_000
    # A shared conversation (even Alex's) can't touch it, and says why without naming it.
    shared = tools_for(pools, cv.create_thread(db, pools.sid, pools.alex.id, shared=True))
    with pytest.raises(Exception, match="goal not found here. A private goal can only be changed in its owner's"):
        adjust(shared, {"action": "take_back", "goal_id": surprise, "amount": 100})
    # Private and shared changes don't mix in one card.
    with pytest.raises(Exception, match="propose changes to private goals separately"):
        adjust(alexs, {"action": "set_aside", "goal_id": surprise, "amount": 100},
               {"action": "set_aside", "goal_id": pools.lisbon, "amount": 100})
    # Its own pool: the shared pool's free money doesn't help it, and a move across pools is refused.
    with pytest.raises(Exception, match="draw on different accounts"):
        adjust(alexs, {"action": "move", "goal_id": pools.lisbon, "to_goal_id": surprise, "amount": 1})
    with pytest.raises(Exception, match=r"\$1,700 is free in your own accounts"):
        adjust(alexs, {"action": "set_aside", "goal_id": surprise, "amount": 1800})
    ok = adjust(alexs, {"action": "set_aside", "goal_id": surprise, "amount": 200})
    assert ok["summary"].endswith("Free in your own accounts after this: $1,500. Nothing moves between accounts. "
                                  "Only you will see it.")
    _, note = proposals.decide_with_note(db, ok["proposal_id"], pools.alex.id, accept=True)
    assert tuple(db.execute("SELECT audience, audience_user_id FROM log_entries WHERE id = ?", (note,)).fetchone()) == (
        "private", pools.alex.id)
    assert goals.held(db, surprise) == 50_000


# ---------------------------------------------------------------- purging --

def test_disconnecting_a_pool_account_keeps_the_goal_and_may_leave_it_short(pools):
    db = pools.db
    goals.set_aside(db, pools.alex_only, pools.alex.id, pools.lisbon, 120_000, TODAY)
    visa = goals.save(db, pools.sid, pools.alex.id, goals.clean(db, pools.space, {
        "goal_id": None, "kind": "pay_down", "name": "Visa", "account_id": pools.visa}, TODAY), TODAY)
    conn = db.execute("SELECT connection_id FROM accounts WHERE id = ?", (pools.savings,)).fetchone()[0]
    purge.delete_connections(db, [conn])
    assert db.execute("SELECT count(*) FROM piggy_banks WHERE id = ?", (visa,)).fetchone()[0] == 0  # its account went
    p = goals.pool(db, pools.sid, None)
    assert (p.balance_minor, p.set_aside_minor, p.short_minor) == (100_000, 120_000, 20_000)
    assert goals.held(db, pools.lisbon) == 120_000


def test_leaving_takes_your_private_goals_and_their_history(pools):
    db = pools.db
    conn, tok = pools.link(pools.sam, "Sam Bank")
    pools.sync(conn, tok, SyncBatch(accounts=[acct("s-save", name="Sam Savings", current=80_000)]))
    set_account_visibility(db, pools.account_id("s-save"), pools.sam.id, "private")
    mine = pool_goal(db, pools.sid, pools.sam.id, pools.sam_only, name="Sam's own", pool="personal")
    goals.set_aside(db, pools.sam_only, pools.sam.id, mine, 30_000, TODAY)
    goals.set_aside(db, pools.sam_only, pools.sam.id, pools.car, 10_000, TODAY)  # for the space's goal: it stays
    purge.remove_member(db, pools.provider, pools.box, pools.sid, pools.sam.id, pools.sam.id)
    assert db.execute("SELECT count(*) FROM piggy_banks WHERE id = ?", (mine,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM goal_events WHERE piggy_bank_id = ?", (mine,)).fetchone()[0] == 0
    assert goals.held(db, pools.car) == 10_000


def test_deleting_the_space_deletes_set_asides(pools):
    db = pools.db
    goals.set_aside(db, pools.alex_only, pools.alex.id, pools.lisbon, 1_000, TODAY)
    purge.delete_space(db, pools.provider, pools.box, pools.sid, pools.alex.id)
    assert db.execute("SELECT count(*) FROM goal_events").fetchone()[0] == 0


# ------------------------------------------------------------ demo, migration --

def test_demo_lisbon_sets_money_aside_from_the_shared_accounts():
    from piglet import demo
    from piglet.spaces import create_user
    db = connect(":memory:")
    migrate(db)
    v = create_user(db, "v@example.com", "V")
    sid, _ = demo.get_or_create(db, v, at=at_local(D("2026-10-17"), tz="UTC"))
    rows = {r["name"]: r for r in goals.rows(db, scope_for(db, Audience(sid, v.id)), "2026-10")}
    lisbon, visa = rows["Lisbon trip"], rows["Pay off the Visa"]
    assert lisbon["account_id"] is None and lisbon["audience_user_id"] is None and visa["account_id"] is not None
    e = goals.evaluate(db, lisbon, D("2026-10-17"), history=True)
    assert e["progress_minor"] == 124_000 and e["pool"]["short_minor"] == 0 and e["pace"]["status"] == "ahead"
    assert len(e["history"]) == 91 and e["history"][0]["progress_minor"] == 0
    whose = {r[0] for r in db.execute("SELECT actor FROM goal_events WHERE piggy_bank_id = ?", (lisbon["id"],))}
    assert len(whose) == 2  # both of them set money aside


def test_existing_account_goals_keep_working_after_the_pool_migration(tmp_path):
    db = connect(tmp_path / "old.sqlite3")
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at INTEGER NOT NULL) STRICT")
    for version, name, sql in _migrations():
        if version < 22:
            db.executescript("PRAGMA foreign_keys = OFF;\nBEGIN;\n" + sql
                             + f"\nINSERT INTO schema_migrations VALUES ({version}, '{name}', 0);\nCOMMIT;")
    db.execute("PRAGMA foreign_keys = ON")
    u, sp, conn, a, pig, th, prop = ("usr_01M4SR6ZWF3JBX1FANKB5NWJ5J", "sp_01M4SR6ZWF3JBX1FANKB5NWJ5J",
                                     "conn_01M4SR6ZWF3JBX1FANKB5NWJ5J", "acct_01M4SR6ZWF3JBX1FANKB5NWJ5J",
                                     "pig_01M4SR6ZWF3JBX1FANKB5NWJ5J", "th_01M4SR6ZWF3JBX1FANKB5NWJ5J",
                                     "prop_01M4SR6ZWF3JBX1FANKB5NWJ5J")
    db.execute("INSERT INTO users (id, email, display_name, created_at) VALUES (?, 'a@example.com', 'A', 0)", (u,))
    db.execute("INSERT INTO spaces (id, name, created_at) VALUES (?, 'S', 0)", (sp,))
    db.execute("INSERT INTO memberships (space_id, user_id, role, joined_at) VALUES (?, ?, 'owner', 0)", (sp, u))
    db.execute("INSERT INTO connections (id, space_id, owner_user_id, provider, provider_item_id, institution_name, "
               "status, credential_enc, created_at) VALUES (?, ?, ?, 'plaid', 'item', 'Bank', 'ok', x'00', 0)", (conn, sp, u))
    db.execute("INSERT INTO accounts (id, connection_id, space_id, provider_account_id, name, type, currency, "
               "created_at) VALUES (?, ?, ?, 'p', 'Savings', 'depository', 'USD', 0)", (a, conn, sp))
    db.execute("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, '2026-10-01', 80000)", (a,))
    db.execute("INSERT INTO piggy_banks (id, space_id, name, position, kind, account_id, start_balance_minor, start_date, "
               "count_existing, created_by, created_at) VALUES (?, ?, 'Trip', 0, 'save', ?, 50000, '2026-09-01', 0, ?, 0)",
               (pig, sp, a, u))
    db.execute("INSERT INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, amount_minor, target_minor, "
               "created_by, created_at) VALUES (?, ?, '2026-09', 0, 100000, ?, 0)", (pig, sp, u))
    db.execute("INSERT INTO threads (id, space_id, audience, created_by, created_at, updated_at) "
               "VALUES (?, ?, 'shared', ?, 0, 0)", (th, sp, u))
    db.execute("INSERT INTO proposals (id, space_id, thread_id, kind, payload_json, summary, created_at) "
               "VALUES (?, ?, ?, 'goal', '{}', 'Save', 0)", (prop, sp, th))
    db.commit()
    assert migrate(db)[:2] == ["0022_goal_pools.sql", "0023_card_statements.sql"]
    g = goals.get(db, scope_for(db, Audience(sp)), pig)
    e = goals.evaluate(db, g, D("2026-10-12"))
    assert (e["progress_minor"], e["pool"], e["account"]) == (30_000, None, "Savings")
    assert db.execute("SELECT kind FROM proposals WHERE id = ?", (prop,)).fetchone()[0] == "goal"
    assert goals.pools_for(db, scope_for(db, Audience(sp))) == []  # no pool goals: nothing to report
