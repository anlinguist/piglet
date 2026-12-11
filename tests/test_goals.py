"""Goals (goals.py): savings and pay-down goals measured from balances. The math (progress,
baselines, going backwards, needed amounts, lens windows, pace, projections), proposals, alerts,
what goals stay out of, account changes, disconnecting and leaving, and the API. Who sees what is
in test_visibility.py."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from piglet import conversation as cv
from piglet import goals, piggy_banks, piggy_views, proactive, proposals, purge
from piglet.goals import GoalError
from piglet.providers.base import ProviderLiability, SyncBatch
from piglet.scope import Audience, scope_for
from piglet.spaces import set_account_visibility

from .conftest import TODAY, acct, make_piggy_bank, txn
from .test_agent_tools import tools_for
from .test_chat_api import api, go  # noqa: F401  (the fixture)

D = date.fromisoformat


def snap(db, account_id: str, day: str | date, minor: int) -> None:
    db.execute("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, ?, ?) "
               "ON CONFLICT (account_id, as_of_date) DO UPDATE SET current_minor = excluded.current_minor",
               (account_id, str(day), minor))


def make_goal(db, sid: str, actor_id: str, scope, today: date, **raw) -> str:
    """Create a goal the way an accepted proposal does."""
    spec = goals.clean(db, scope, {"goal_id": None, **raw}, today)
    return goals.save(db, sid, actor_id, spec, today)


def at_noon(day: date, tz: str = "America/Denver") -> float:
    return datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo(tz)).timestamp()


@pytest.fixture
def saver(home):
    """The home space plus a shared savings account (Alex's) and a shared Visa with terms."""
    conn, tok = home.link(home.alex, "Harbor")
    home.provider.liabilities_for[tok] = (
        [acct("visa", name="Visa", type="credit", current=400_000)],
        [ProviderLiability("visa", "credit", 22.9, 9_900, "2026-11-05", 330_000, 20_000, "2026-10-05", {})])
    home.sync(conn, tok, SyncBatch(accounts=[acct("savings", name="Harbor Savings", current=50_000),
                                             acct("visa", name="Visa", type="credit", current=400_000)]))
    home.savings, home.visa = home.account_id("savings"), home.account_id("visa")
    home.space = scope_for(home.db, Audience(home.sid))
    home.alex_only = scope_for(home.db, Audience(home.sid, home.alex.id))
    home.sam_only = scope_for(home.db, Audience(home.sid, home.sam.id))
    return home


# --------------------------------------------------------------------- math --

def test_progress_and_total_for_each_kind_and_baseline():
    # Save, not counting the $500 already there: only what's added counts.
    assert goals.progress("save", 50_000, False, 174_000) == 124_000
    # Counting it: the whole balance.
    assert goals.progress("save", 50_000, True, 174_000) == 174_000
    assert goals.total("save", 300_000, 50_000) == 300_000
    # Pay down from $4,000 to $0: paid = start - balance, and it goes backwards when it grows.
    assert goals.progress("pay_down", 400_000, False, 330_000) == 70_000
    assert goals.progress("pay_down", 400_000, False, 412_000) == -12_000
    assert goals.total("pay_down", 50_000, 400_000) == 350_000


def test_needed_per_month_week_and_paycheck():
    # Oct 12 to Jun 1 2027 is 233 days counting both.
    n = goals.needed(176_000, D("2026-10-12"), D("2027-06-01"), piggy_views.PaySchedule("biweekly", D("2026-10-09"), None))
    assert n == {"per_month_minor": 22_992, "per_week_minor": 5_288, "per_paycheck_minor": 10_576}
    # Never more than what's remaining; nothing when the date has passed.
    assert goals.needed(1_000, D("2026-10-12"), D("2026-10-13"))["per_month_minor"] == 1_000
    assert goals.needed(1_000, D("2026-10-12"), D("2026-10-11")) is None


def test_lens_windows_are_not_clipped_to_the_month():
    # Thu Oct 29: the week runs to Sun Nov 1, the month to Oct 31.
    assert goals.window("week", D("2026-10-29")) == (D("2026-10-26"), D("2026-11-01"))
    assert goals.window("month", D("2026-10-29")) == (D("2026-10-01"), D("2026-10-31"))
    paid_25th = piggy_views.PaySchedule("monthly", D("2026-07-25"), None)
    assert goals.window("pay_period", D("2026-10-03"), paid_25th) == (D("2026-09-25"), D("2026-10-24"))


def test_window_share_spreads_whats_remaining_over_the_days_to_the_date():
    # $1,900 remaining when the week began, 233 days to go: 7/233 of it.
    assert goals.window_share(190_000, 14_000, D("2026-10-12"), D("2026-10-18"), D("2027-06-01")) == {
        "share_minor": 5_709, "done_minor": 14_000, "left_minor": -8_291}
    # A window that reaches the date asks for everything; one past it, too.
    assert goals.window_share(50_000, 0, D("2027-05-26"), D("2027-06-06"), D("2027-06-01"))["share_minor"] == 50_000
    assert goals.window_share(50_000, 0, D("2027-06-08"), D("2027-06-14"), D("2027-06-01"))["share_minor"] == 50_000


def test_pay_off_and_plan_payment_estimates():
    assert goals.pay_off(100_000, 0, 10_000, None) == (10, 0)
    months, interest = goals.pay_off(100_000, 0, 10_000, 12.0)  # 1% a month
    assert months == 11 and 5_000 < interest < 6_500
    assert goals.pay_off(100_000, 0, 1_000, 12.0) is None  # the minimum only covers interest: never
    assert goals.pay_off(100_000, 20_000, 10_000, None) == (8, 0)  # down to a target, not 0
    assert goals.plan_payment(100_000, 0, 10, None) == 10_000
    p = goals.plan_payment(400_000, 0, 6, 22.9)
    assert goals.pay_off(400_000, 0, p, 22.9, 6) is not None and goals.pay_off(400_000, 0, p - 1, 22.9, 6) is None


# ---------------------------------------------------------------- evaluate --

def test_save_goal_progress_lens_pace_and_no_float_money(saver):
    db, today = saver.db, TODAY  # Mon Oct 12
    for day, minor in (("2026-07-01", 50_000), ("2026-08-15", 90_000), ("2026-09-30", 150_000),
                       ("2026-10-11", 160_000), ("2026-10-12", 174_000)):
        snap(db, saver.savings, day, minor)
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-07-01"), kind="save", name="Lisbon trip",
                    account_id=saver.savings, target_minor=300_000, target_date="2027-06-01", count_existing=False,
                    start_balance_minor=50_000, start_date="2026-07-01")
    g = goals.get(db, saver.space, gid)
    e = goals.evaluate(db, g, today, lens="week")
    assert (e["progress_minor"], e["total_minor"], e["remaining_minor"], e["reached"]) == (124_000, 300_000, 176_000, False)
    assert e["balance_as_of"] == "2026-10-12" and e["this_month_minor"] == 24_000 and e["note"] is None
    assert e["needed"]["per_month_minor"] == 22_992
    assert e["period"] == {"lens": "week", "start": "2026-10-12", "end": "2026-10-18", "days_left": 7,
                           "share_minor": 5_709, "done_minor": 14_000, "left_minor": -8_291}
    # This month asks for its share of what was remaining on Sep 30 ($1,000 saved then, $2,000 to go).
    month = goals.evaluate(db, g, today, lens="month")["period"]
    days_through = (D("2027-06-01") - D("2026-10-01")).days + 1
    assert month["share_minor"] == -(-200_000 * 31 // days_through) == 25_410 and month["done_minor"] == 24_000
    # On a straight line from Jul 1 to Jun 1 it should be about $1,030 by now: ahead.
    assert e["pace"]["status"] == "ahead"
    assert e["projection"]["recent_per_month_minor"] > 0 and e["projection"]["reach_date"] < "2027-06-01"
    assert all(not isinstance(v, float) for k, v in e.items() if k.endswith("_minor"))
    # The whole balance counts when they said so: then it's $1,740 of $3,000.
    db.execute("UPDATE piggy_banks SET count_existing = 1 WHERE id = ?", (gid,))
    assert goals.evaluate(db, goals.get(db, saver.space, gid), today)["progress_minor"] == 174_000


def test_save_goal_without_a_date_shows_progress_only_and_caps_at_the_target(saver):
    db = saver.db
    snap(db, saver.savings, "2026-10-12", 420_000)
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-09-01"), kind="save", name="Rainy day",
                    account_id=saver.savings, target_minor=300_000, count_existing=False,
                    start_balance_minor=50_000, start_date="2026-09-01")
    e = goals.evaluate(db, goals.get(db, saver.space, gid), TODAY, lens="week")
    assert e["period"] is None and e["needed"] is None and e["pace"] is None
    assert e["progress_minor"] == 370_000 and e["progress_shown_minor"] == 300_000 and e["reached"] and e["fill"] == 1.0


def test_a_card_without_a_statement_is_measured_by_its_balance_with_projections(saver):
    # The saver's Visa has card terms but no statement date (as in sandbox): today's behaviour,
    # and the API says so. It can go backwards, but a card never gets the "more on the card" note.
    db = saver.db
    for day, minor in (("2026-08-01", 400_000), ("2026-09-30", 310_000), ("2026-10-12", 330_000)):
        snap(db, saver.visa, day, minor)
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-08-01"), kind="pay_down", name="Visa payoff",
                    account_id=saver.visa, target_minor=0, target_date="2027-04-01",
                    start_balance_minor=400_000, start_date="2026-08-01")
    e = goals.evaluate(db, goals.get(db, saver.space, gid), TODAY)
    assert (e["progress_minor"], e["total_minor"], e["remaining_minor"]) == (70_000, 400_000, 330_000)
    assert (e["measured_by"], e["measured_minor"], e["statement"]) == ("balance", 330_000, None)
    assert e["measure_note"] == "Measured by the current balance until the card's statement comes through."
    assert e["this_month_minor"] == -20_000 and e["note"] is None
    p = e["projection"]
    assert p["apr_percent"] == 22.9 and p["minimum_payment_minor"] == 9_900 and p["estimate"]
    # A card's plan is a net reduction (interest and new charges are inside it): $3,300 over six months.
    assert (p["plan_months"], p["plan_payment_minor"]) == (6, 55_000)
    assert "interest_at_plan_minor" not in p and "interest_at_minimum_minor" not in p
    # With no monthly amount set, the plan asks for what the date takes, over the calendar month
    # (no statement): Oct 1's $3,100 to today's $3,300 is $200 up.
    pl = e["plan"]
    assert (pl["monthly_minor"], pl["amount_minor"], pl["since_statement"]) == (0, 55_000, None)
    assert pl["cycle"]["statement"] is False and pl["cycle"]["down_minor"] == -20_000
    assert (e["period"]["share_minor"], e["period"]["left_minor"]) == (55_000, 75_000)
    assert e["needed"]["per_month_minor"] == 55_000 and pl["payoff"]["months"] == 6
    assert p["recent_per_month_minor"] > 0  # $700 down over 72 days
    assert e["fill"] == pytest.approx(70_000 / 400_000)


def test_pay_down_backwards_overall_shows_an_empty_pig(saver):
    db = saver.db
    snap(db, saver.visa, "2026-10-12", 450_000)
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-09-01"), kind="pay_down", name="Visa payoff",
                    account_id=saver.visa, target_minor=0, start_balance_minor=400_000, start_date="2026-09-01")
    e = goals.evaluate(db, goals.get(db, saver.space, gid), TODAY)
    assert e["progress_minor"] == -50_000 and e["progress_shown_minor"] == 0 and e["fill"] == 0.0
    assert e["note"] is None  # a card never says "more on the card than paid"


def test_a_loan_is_measured_by_its_balance_and_says_when_it_grew(home):
    # Nothing new goes on a loan, so its balance is the debt; when it grows anyway, the note says so.
    conn, tok = home.link(home.alex, "Lender")
    home.provider.liabilities_for[tok] = (
        [acct("auto", name="Auto loan", type="loan", current=1_200_000)],
        [ProviderLiability("auto", "student", 6.5, 25_000, "2026-11-01", 1_210_000, 25_000, "2026-10-01", {},
                           "2026-09-15")])
    home.sync(conn, tok, SyncBatch(accounts=[acct("auto", name="Auto loan", type="loan", current=1_200_000)]))
    loan = home.account_id("auto")
    space = scope_for(home.db, Audience(home.sid))
    for day, minor in (("2026-08-01", 1_300_000), ("2026-09-30", 1_190_000), ("2026-10-12", 1_200_000)):
        snap(home.db, loan, day, minor)
    gid = make_goal(home.db, home.sid, home.alex.id, space, D("2026-08-01"), kind="pay_down", name="Car",
                    account_id=loan, target_minor=0, start_balance_minor=1_300_000, start_date="2026-08-01")
    e = goals.evaluate(home.db, goals.get(home.db, space, gid), TODAY)
    assert (e["measured_by"], e["measured_minor"], e["statement"], e["measure_note"]) == ("balance", 1_200_000, None, None)
    assert e["progress_minor"] == 100_000 and e["note"] == "$100 more on the loan than paid this month"
    # A loan's statement isn't kept as a card's is.
    assert home.db.execute("SELECT count(*) FROM card_statements").fetchone()[0] == 0


# ------------------------------------------------------------- validation --

def test_clean_checks_kinds_accounts_baselines_and_names(saver):
    db, sp, today = saver.db, saver.space, TODAY
    base = {"goal_id": None, "kind": "save", "name": "Lisbon", "account_id": saver.savings, "target_minor": 300_000,
            "target_date": "2027-06-01", "count_existing": None}
    with pytest.raises(GoalError, match="already holds \\$500: ask whether"):
        goals.clean(db, sp, base, today)
    spec = goals.clean(db, sp, {**base, "count_existing": False}, today)
    assert (spec.start_balance_minor, spec.start_date, spec.audience_user_id) == (50_000, "2026-10-12", None)
    for bad, msg in (({"kind": "pay_down"}, "credit card or loan"), ({"target_minor": 0}, "amount to save"),
                     ({"target_date": "2026-10-12"}, "after today"), ({"target_date": "June"}, "YYYY-MM-DD"),
                     ({"account_id": saver.account_id("a-card")}, "private conversation"),
                     ({"name": "x" * 41}, "1-40"), ({"kind": "spend"}, "save or pay_down")):
        with pytest.raises(GoalError, match=msg):
            goals.clean(db, sp, {**base, "count_existing": False, **bad}, today)
    with pytest.raises(GoalError, match="reaches that target"):
        goals.clean(db, sp, {**base, "count_existing": True, "target_minor": 40_000}, today)
    with pytest.raises(GoalError, match="already at or below"):
        goals.clean(db, sp, {**base, "kind": "pay_down", "account_id": saver.visa, "target_minor": 500_000}, today)
    # Names are shared with the space's piggy banks; one goal per account.
    make_piggy_bank(db, saver.sid, saver.alex.id, "Groceries", 50_000)
    with pytest.raises(GoalError, match="already a piggy bank called"):
        goals.clean(db, sp, {**base, "count_existing": False, "name": "groceries"}, today)
    goals.save(db, saver.sid, saver.alex.id, spec, today)
    with pytest.raises(GoalError, match="already has a goal \\(“Lisbon”\\)"):
        goals.clean(db, sp, {**base, "count_existing": False, "name": "Other"}, today)


def test_changing_a_goal_applies_from_now_on(saver):
    db = saver.db
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-08-03"), kind="save", name="Lisbon",
                    account_id=saver.savings, target_minor=300_000, target_date="2027-06-01", count_existing=False,
                    start_balance_minor=50_000, start_date="2026-08-03")
    spec = goals.clean(db, saver.space, {"goal_id": gid, "name": "Lisbon in May", "target_minor": 350_000,
                                         "target_date": "2027-05-01"}, TODAY)
    assert (spec.kind, spec.account_id, spec.start_balance_minor, spec.start_date) == ("save", saver.savings, 50_000, "2026-08-03")
    goals.save(db, saver.sid, saver.alex.id, spec, TODAY)
    versions = db.execute("SELECT effective_from, target_minor, target_date FROM piggy_bank_amounts "
                          "WHERE piggy_bank_id = ? ORDER BY effective_from", (gid,)).fetchall()
    assert [tuple(v) for v in versions] == [("2026-08", 300_000, "2027-06-01"), ("2026-10", 350_000, "2027-05-01")]
    g = goals.get(db, saver.space, gid)
    assert (g["name"], g["target_minor"]) == ("Lisbon in May", 350_000)


# -------------------------------------------- goals stay out of the budget --

def test_goals_are_never_spending_piggy_banks(saver):
    db, sp = saver.db, saver.space
    pig = make_piggy_bank(db, saver.sid, saver.alex.id, "Groceries", 50_000)
    gid = make_goal(db, saver.sid, saver.alex.id, sp, TODAY, kind="save", name="Lisbon", account_id=saver.savings,
                    target_minor=300_000, count_existing=False)
    st = piggy_banks.status(db, sp, "2026-10")
    assert [r["id"] for r in st["piggy_banks"]] == [pig] and st["piggy_banks"][0]["kind"] == "spend"
    assert piggy_banks.recap(db, sp, "2026-10")["piggy_banks"][0]["id"] == pig
    assert goals.get(db, sp, gid)["name"] == "Lisbon"
    for call in (lambda: piggy_banks.move(db, saver.sid, saver.alex.id, month="2026-10", from_id=pig, to_id=gid,
                                          amount_minor=100),
                 lambda: piggy_banks.remove(db, saver.sid, saver.alex.id, gid, "2026-10"),
                 lambda: piggy_banks.sort(db, sp, saver.alex.id, db.execute(
                     "SELECT id FROM transactions LIMIT 1").fetchone()[0], gid)):
        with pytest.raises(piggy_banks.PiggyBankError, match="piggy bank not found"):
            call()
    # A spending proposal with a goal's name doesn't turn into changing the goal.
    with pytest.raises(piggy_banks.PiggyBankError, match="already a piggy bank called"):
        make_piggy_bank(db, saver.sid, saver.alex.id, "Lisbon", 10_000)
    # Nor does a goal count toward the 20 piggy banks, or a view proposal take one.
    with pytest.raises(piggy_views.ViewError, match="piggy bank not found"):
        piggy_views.clean(db, saver.sid, saver.alex.id, {"piggy_banks": [{"piggy_bank_id": gid, "lens": "week"}]}, TODAY)


# --------------------------------------------------------------- proposals --

def test_proposing_and_accepting_a_goal_in_a_shared_conversation(saver, frozen_today):
    db = saver.db
    thread = cv.create_thread(db, saver.sid, saver.alex.id, shared=True)
    tools = tools_for(saver, thread)
    tools.today = TODAY
    with pytest.raises(Exception, match="ask whether that counts"):
        tools.dispatch("propose_goal", {"goal_id": "", "kind": "save", "name": "Lisbon trip", "account_id": saver.savings,
                                        "target_amount": 3000, "target_date": "2027-06-01", "count_existing": None})
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "save", "name": "Lisbon trip",
                                          "account_id": saver.savings, "target_amount": 3000,
                                          "target_date": "2027-06-01", "count_existing": False})
    assert out["summary"] == ("Save $3,000 for Lisbon trip by Jun 1, 2027 in Harbor Savings ••ings, counting from "
                              "today's $500: about $392 a month.")
    visa = tools.dispatch("propose_goal", {"goal_id": "", "kind": "pay_down", "name": "Visa payoff",
                                           "account_id": saver.visa, "target_amount": 0, "target_date": "2027-06-01",
                                           "count_existing": None})
    assert visa["summary"] == ("Pay Visa ••visa off by Jun 1, 2027: bringing it down about $500 a month (Visa "
                               "payoff, $4,000 owed now). It's on top of new purchases: each month's payments cover "
                               "them and the interest, plus this.")
    # Sam accepts it; the note goes to the space and names nothing new.
    res, note = proposals.decide_with_note(db, out["proposal_id"], saver.sam.id, accept=True)
    assert res["status"] == "accepted"
    entry = db.execute("SELECT * FROM log_entries WHERE id = ?", (note,)).fetchone()
    assert entry["audience"] == "shared" and "Sam accepted: Save $3,000" in entry["text"]
    assert json.loads(entry["payload_json"])["account_id"] == saver.savings
    goal = db.execute("SELECT * FROM piggy_banks WHERE kind = 'save'").fetchone()
    assert (goal["start_balance_minor"], goal["count_existing"], goal["audience_user_id"]) == (50_000, 0, None)
    # The goals tool reports it; removing it is a proposal too.
    seen = tools.dispatch("goals", {})["goals"]
    assert [g["name"] for g in seen] == ["Lisbon trip"] and seen[0]["saved"] == "0.00" and seen[0]["of"] == "3000.00"
    rm = tools.dispatch("propose_remove_goal", {"goal_id": goal["id"]})
    assert rm["summary"] == "Stop the Lisbon trip goal on Harbor Savings ••ings (the account itself doesn't change)."
    proposals.decide(db, rm["proposal_id"], saver.alex.id, accept=True)
    assert tools.dispatch("goals", {})["goals"] == []


def test_a_goal_proposal_is_checked_again_when_accepted(saver):
    db = saver.db
    thread = cv.create_thread(db, saver.sid, saver.alex.id, shared=True)
    tools = tools_for(saver, thread)
    tools.today = TODAY
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "pay_down", "name": "Visa payoff",
                                          "account_id": saver.visa, "target_amount": 0, "target_date": "",
                                          "count_existing": None})
    # Alex makes the Visa private before anyone accepts: the shared conversation can't see it now.
    set_account_visibility(db, saver.visa, saver.alex.id, "private")
    with pytest.raises(proposals.ProposalError, match="couldn't apply it: account not found here"):
        proposals.decide(db, out["proposal_id"], saver.sam.id, accept=True)
    assert db.execute("SELECT count(*) FROM piggy_banks WHERE kind != 'spend'").fetchone()[0] == 0


def test_a_private_account_goal_only_in_its_owners_private_conversation(saver):
    db = saver.db
    card = saver.account_id("a-card")
    snap(db, card, TODAY, 100_000)
    shared = tools_for(saver, cv.create_thread(db, saver.sid, saver.alex.id, shared=True))
    sams = tools_for(saver, cv.create_thread(db, saver.sid, saver.sam.id, shared=False))
    mine_thread = cv.create_thread(db, saver.sid, saver.alex.id, shared=False)
    mine = tools_for(saver, mine_thread)
    args = {"goal_id": "", "kind": "pay_down", "name": "My card", "account_id": card, "target_amount": 0,
            "target_date": "", "count_existing": None}
    for t in (shared, sams):
        with pytest.raises(Exception, match="private conversation"):
            t.dispatch("propose_goal", args)
    out = mine.dispatch("propose_goal", args)
    assert out["summary"].endswith("Only you will see it.")
    _, note = proposals.decide_with_note(db, out["proposal_id"], saver.alex.id, accept=True)
    entry = db.execute("SELECT audience, audience_user_id FROM log_entries WHERE id = ?", (note,)).fetchone()
    assert tuple(entry) == ("private", saver.alex.id)
    goal = db.execute("SELECT * FROM piggy_banks WHERE kind = 'pay_down'").fetchone()
    assert goal["audience_user_id"] == saver.alex.id
    # A shared goal can share its name with a private one; the private one never blocks anyone else.
    assert goals.clean(db, saver.space, {"goal_id": None, "kind": "pay_down", "name": "My card",
                                         "account_id": saver.visa, "target_minor": 0}, TODAY).name == "My card"


# ------------------------------------------------------------------ alerts --

def test_goal_reached_and_behind_alerts_once_for_the_goals_audience(saver):
    db = saver.db
    snap(db, saver.savings, "2026-08-01", 50_000)
    snap(db, saver.savings, "2026-10-12", 60_000)
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, D("2026-08-01"), kind="save", name="Lisbon",
                    account_id=saver.savings, target_minor=300_000, target_date="2027-02-01", count_existing=False,
                    start_balance_minor=50_000, start_date="2026-08-01")
    at = at_noon(TODAY)
    behind = proactive.goal_alerts(db, at)
    assert len(behind) == 1 and behind[0].audience == Audience(saver.sid) and behind[0].title == "Goal behind pace"
    text = db.execute("SELECT text FROM log_entries WHERE id = ?", (behind[0].entry_id,)).fetchone()[0]
    assert text.startswith("**Lisbon** is a little behind: $100 of $3,000 saved. About $") and "by Feb 1, 2027." in text
    assert proactive.goal_alerts(db, at) == [] and proactive.goal_alerts(db, at + 86400 * 5) == []  # once a month
    # Not before the 10th, and not for a goal younger than a month.
    assert proactive.goal_alerts(db, at_noon(D("2026-11-03"))) == []
    snap(db, saver.savings, "2026-11-20", 360_000)
    done = proactive.goal_alerts(db, at_noon(D("2026-11-20")))
    assert [e.title for e in done] == ["Goal reached"]
    assert db.execute("SELECT text FROM log_entries WHERE id = ?", (done[0].entry_id,)).fetchone()[0] == (
        "**Lisbon** is done: $3,100 saved in Harbor Savings ••ings.")
    assert proactive.goal_alerts(db, at_noon(D("2026-11-21"))) == []
    # Hidden account: nobody hears about it.
    db.execute("UPDATE piggy_banks SET removed_from = NULL WHERE id = ?", (gid,))
    db.execute("UPDATE accounts SET hidden = 1 WHERE id = ?", (saver.savings,))
    assert proactive.goal_alerts(db, at_noon(D("2026-12-15"))) == []


# --------------------------------------------- account changes and purging --

def test_a_goal_follows_its_accounts_visibility(saver):
    db = saver.db
    gid = make_goal(db, saver.sid, saver.alex.id, saver.space, TODAY, kind="pay_down", name="Visa payoff",
                    account_id=saver.visa, target_minor=0)

    def who():
        return {name for name, aud in (("space", Audience(saver.sid)), ("alex", Audience(saver.sid, saver.alex.id)),
                                       ("sam", Audience(saver.sid, saver.sam.id)))
                if goals.rows(db, scope_for(db, aud), "2026-10")}
    assert who() == {"space", "alex", "sam"}
    set_account_visibility(db, saver.visa, saver.alex.id, "private")  # a space goal on a now-private card
    g = db.execute("SELECT * FROM piggy_banks WHERE id = ?", (gid,)).fetchone()
    assert who() == {"alex"} and goals.audience_of(db, g) == Audience(saver.sid, saver.alex.id)
    set_account_visibility(db, saver.visa, saver.alex.id, "shared")
    assert who() == {"space", "alex", "sam"} and goals.audience_of(db, g) == Audience(saver.sid)
    # A private goal stays private when its account is shared later.
    card = saver.account_id("a-card")
    snap(db, card, TODAY, 100_000)
    mine = make_goal(db, saver.sid, saver.alex.id, saver.alex_only, TODAY, kind="pay_down", name="Card",
                     account_id=card, target_minor=0)
    set_account_visibility(db, card, saver.alex.id, "shared")
    ids = lambda aud: {r["id"] for r in goals.rows(db, scope_for(db, aud), "2026-10")}  # noqa: E731
    assert mine in ids(Audience(saver.sid, saver.alex.id))
    assert mine not in ids(Audience(saver.sid)) | ids(Audience(saver.sid, saver.sam.id))
    p = db.execute("SELECT * FROM piggy_banks WHERE id = ?", (mine,)).fetchone()
    assert goals.audience_of(db, p) == Audience(saver.sid, saver.alex.id)


def test_disconnecting_deletes_a_banks_goals_and_what_mentions_them(saver):
    db = saver.db
    snap(db, saver.savings, "2026-08-01", 50_000)
    snap(db, saver.savings, "2026-10-12", 60_000)
    thread = cv.create_thread(db, saver.sid, saver.alex.id, shared=True)
    tools = tools_for(saver, thread)
    tools.today = D("2026-08-01")
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "save", "name": "Lisbon", "account_id": saver.savings,
                                          "target_amount": 3000, "target_date": "2027-02-01", "count_existing": False})
    _, note = proposals.decide_with_note(db, out["proposal_id"], saver.alex.id, accept=True)
    gid = db.execute("SELECT id FROM piggy_banks WHERE kind = 'save'").fetchone()[0]
    db.execute("UPDATE piggy_banks SET start_date = '2026-08-01' WHERE id = ?", (gid,))
    from piglet.piggy_views import save_order
    save_order(db, saver.sid, saver.sam.id, [gid], "2026-10")
    alert = proactive.goal_alerts(db, at_noon(TODAY))[0]
    conn = db.execute("SELECT connection_id FROM accounts WHERE id = ?", (saver.savings,)).fetchone()[0]
    purge.delete_connections(db, [conn])
    for sql in ("SELECT count(*) FROM piggy_banks WHERE id = ?", "SELECT count(*) FROM piggy_bank_amounts WHERE piggy_bank_id = ?",
                "SELECT count(*) FROM piggy_bank_order WHERE piggy_bank_id = ?"):
        assert db.execute(sql, (gid,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM log_entries WHERE id IN (?, ?)", (note, alert.entry_id)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM alerts_sent WHERE key LIKE 'goal:%'").fetchone()[0] == 0
    prop = db.execute("SELECT summary FROM proposals WHERE id = ?", (out["proposal_id"],)).fetchone()[0]
    assert prop == "A goal on a bank that was disconnected"


def test_leaving_deletes_your_goals_and_their_banks(saver):
    db = saver.db
    card = saver.account_id("s-card")
    snap(db, card, TODAY, 90_000)
    sams = make_goal(db, saver.sid, saver.sam.id, saver.sam_only, TODAY, kind="pay_down", name="Card",
                     account_id=card, target_minor=0)
    space = make_goal(db, saver.sid, saver.alex.id, saver.space, TODAY, kind="pay_down", name="Visa",
                      account_id=saver.visa, target_minor=0)
    purge.remove_member(db, saver.provider, saver.box, saver.sid, saver.sam.id, saver.sam.id)
    assert {r[0] for r in db.execute("SELECT id FROM piggy_banks WHERE kind != 'spend'")} == {space}
    assert sams not in {r[0] for r in db.execute("SELECT piggy_bank_id FROM piggy_bank_amounts")}


# --------------------------------------------------------------------- API --

def test_home_lists_goals_with_lens_amounts_and_the_sheet_has_history(api):
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    joint = api.account_id("joint")
    for days, minor in ((60, 20_000), (30, 50_000), (1, 90_000), (0, 100_000)):
        snap(db, joint, today - timedelta(days=days), minor)
    gid = make_goal(db, api.sid, api.alex.id, scope_for(db, Audience(api.sid)), today - timedelta(days=60),
                    kind="save", name="Lisbon", account_id=joint, target_minor=300_000,
                    target_date=(today + timedelta(days=200)).isoformat(), count_existing=False,
                    start_balance_minor=20_000, start_date=(today - timedelta(days=60)).isoformat())
    pig = make_piggy_bank(db, api.sid, api.alex.id, "Groceries", 50_000, month=today.strftime("%Y-%m"))

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            month = (await a.get(f"{api.sp}/piggy-banks")).json()
            week = (await s.get(f"{api.sp}/piggy-banks?view=week")).json()
            detail = (await s.get(f"{api.sp}/piggy-banks/{gid}?view=week")).json()
            order = await s.put(f"{api.sp}/piggy-banks/order", json={"ids": [gid, pig]})
            after = (await s.get(f"{api.sp}/piggy-banks")).json()
            alexs = (await a.get(f"{api.sp}/piggy-banks")).json()
            return month, week, detail, order, after, alexs
    month, week, detail, order, after, alexs = go(flow)
    rows = {r["id"]: r for r in month["piggy_banks"]}
    assert rows[pig]["kind"] == "spend" and rows[gid]["kind"] == "save"
    g = rows[gid]["goal"]
    assert (g["progress_minor"], g["total_minor"], g["period"]["lens"]) == (80_000, 300_000, "month")
    assert next(r for r in week["piggy_banks"] if r["id"] == gid)["goal"]["period"]["lens"] == "week"
    assert detail["piggy_bank"]["goal"]["history"][-1] == {"date": today.isoformat(), "balance_minor": 100_000,
                                                           "progress_minor": 80_000}
    assert order.status_code == 200 and [r["id"] for r in after["piggy_banks"]] == [gid, pig]
    assert [r["id"] for r in alexs["piggy_banks"]][0] == pig  # Sam's order is Sam's


def test_demo_has_goals_with_history(tmp_path):
    from piglet import demo
    from piglet.db import connect, migrate
    from piglet.spaces import create_user
    db = connect(":memory:")
    migrate(db)
    v = create_user(db, "v@example.com", "V")
    at = at_noon(D("2026-10-17"), "UTC")
    sid, _ = demo.get_or_create(db, v, at=at)
    rows = goals.rows(db, scope_for(db, Audience(sid, v.id)), "2026-10")
    assert [(r["name"], r["kind"]) for r in rows] == [("Lisbon trip", "save"), ("Pay off the Visa", "pay_down")]
    for r in rows:
        e = goals.evaluate(db, r, D("2026-10-17"), history=True)
        assert len(e["history"]) > 60 and 0 < e["progress_minor"] < e["total_minor"]
        # Lisbon has a date and is ahead of it; the Visa is a plan that pays it off.
        assert e["pace"]["status"] in ("ahead", "on_pace") if r["kind"] == "save" else "date" in e["plan"]["payoff"]
    assert proactive.goal_alerts(db, at) == []
    # Jordan sees them too (both are on shared accounts).
    jordan = db.execute("SELECT id FROM users WHERE stand_in = 1").fetchone()[0]
    assert len(goals.rows(db, scope_for(db, Audience(sid, jordan)), "2026-10")) == 2


# ---------------------------------------------- a card's statements and plan --

def test_carried_balance_math():
    S = goals.Statement
    sep = S(D("2026-09-03"), 300_000, D("2026-09-28"))
    # Payments and credits since the statement bring it down; purchases aren't credits, so they never count.
    c = goals.Carried([sep], [(D("2026-09-10"), 50_000), (D("2026-10-01"), 5_000)], [])
    assert c.on(D("2026-09-02")) is None  # before any statement: nothing to go on
    assert (c.on(D("2026-09-03")), c.on(D("2026-09-10")), c.on(D("2026-10-12"))) == (300_000, 250_000, 245_000)
    # Paid in full: nothing carried (never below 0).
    c = goals.Carried([sep], [(D("2026-09-20"), 310_000)], [])
    assert c.on(D("2026-09-20")) == 0
    # The next statement follows one paid in full: it's in its grace period until it's due...
    oct_ = S(D("2026-10-03"), 90_000, D("2026-10-28"))
    c = goals.Carried([sep, oct_], [(D("2026-09-20"), 300_000), (D("2026-10-20"), 40_000)], [])
    assert c.in_grace(1, D("2026-10-28")) and c.on(D("2026-10-28")) == 0
    # ...and carried from then on if it wasn't paid in full.
    assert not c.in_grace(1, D("2026-10-29")) and c.on(D("2026-10-29")) == 50_000
    # After one that wasn't paid in full there's no grace: the whole statement is carried at once.
    c = goals.Carried([sep, oct_], [(D("2026-09-20"), 200_000), (D("2026-10-20"), 40_000)], [])
    assert (c.on(D("2026-10-03")), c.on(D("2026-10-20"))) == (90_000, 50_000)
    # Never more than the card's balance that day.
    c = goals.Carried([sep], [], [(D("2026-09-03"), 280_000)])
    assert c.on(D("2026-09-05")) == 280_000


@pytest.fixture
def card(home):
    """A shared Visa whose Sep 28 statement said $3,300, due Oct 23; since then a $800 purchase,
    a $500 payment and a $50 refund."""
    conn, tok = home.link(home.alex, "Harbor")
    home.conn, home.tok = conn, tok
    visa = acct("visa", name="Visa", type="credit", current=357_500)
    home.provider.liabilities_for[tok] = (
        [visa], [ProviderLiability("visa", "credit", 22.9, 9_900, "2026-10-23", 330_000, 50_000, "2026-10-05",
                                   {"last_statement_issue_date": "2026-09-28"}, "2026-09-28")])
    home.sync(conn, tok, SyncBatch(accounts=[visa], added=[
        txn("visa", -80_000, date="2026-10-01", merchant="Hotel"),
        txn("visa", 50_000, date="2026-10-05", merchant="Payment", primary="LOAN_PAYMENTS"),
        txn("visa", 5_000, date="2026-10-08", merchant="Hotel")]))
    home.visa = home.account_id("visa")
    home.space = scope_for(home.db, Audience(home.sid))
    return home


def test_a_card_goal_is_a_payoff_plan_counted_from_its_statement(card):
    db = card.db
    assert db.execute("SELECT last_statement_date FROM liabilities WHERE account_id = ?", (card.visa,)).fetchone()[0] == "2026-09-28"
    assert [tuple(r) for r in db.execute("SELECT statement_date, balance_minor, due_date FROM card_statements")] == [
        ("2026-09-28", 330_000, "2026-10-23")]
    thread = cv.create_thread(db, card.sid, card.alex.id, shared=True)
    tools = tools_for(card, thread)
    tools.today = TODAY
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "pay_down", "name": "Visa payoff",
                                          "account_id": card.visa, "target_amount": 0, "target_date": "",
                                          "count_existing": None, "monthly_amount": 600})
    # It counts from the statement, so the $500 payment and $50 refund since count; what's owed now
    # includes the hotel.
    assert out["summary"] == ("Bring Visa ••visa down $600 a month until it's paid off (Visa payoff, $3,575 owed "
                              "now, counting from $3,300 on the Sep 28 statement): paid off around "
                              f"{(TODAY + timedelta(days=round(6 * goals.DAYS_PER_MONTH))):%B %Y}. It's on top of new "
                              "purchases: each month's payments cover them and the interest, plus this.")
    proposals.decide(db, out["proposal_id"], card.sam.id, accept=True)
    g = goals.get(db, card.space, db.execute("SELECT id FROM piggy_banks WHERE kind = 'pay_down'").fetchone()[0])
    assert (g["start_balance_minor"], g["start_date"], g["monthly_minor"]) == (330_000, "2026-09-28", 60_000)
    e = goals.evaluate(db, g, TODAY, lens="week", history=True)
    # What's owed now: $3,300 - $500 - $50 + the $800 hotel. It went up, so nothing shows as paid down.
    assert (e["measured_by"], e["measured_minor"], e["balance_minor"], e["measure_note"]) == ("balance", 357_500, 357_500, None)
    assert (e["progress_minor"], e["progress_shown_minor"], e["total_minor"], e["note"]) == (-27_500, 0, 330_000, None)
    assert e["statement"] == {"date": "2026-09-28", "balance_minor": 330_000, "due_date": "2026-10-23",
                              "paid_since_minor": 55_000, "in_grace": False, "carried_minor": 275_000}
    pl = e["plan"]
    assert pl["since_statement"] == {"date": "2026-09-28", "balance_minor": 330_000, "paid_minor": 55_000,
                                     "charges_minor": 80_000, "interest_minor": 0, "down_minor": -27_500}
    # This statement cycle (the same statement here): $550 paid, $800 charged, so $275 up, not $600 down.
    assert pl["cycle"] == {"start": "2026-09-28", "next": "2026-10-28", "statement": True, "from_minor": 330_000,
                           "paid_minor": 55_000, "charges_minor": 80_000, "interest_minor": 0, "down_minor": -27_500}
    assert pl["typical_charges_minor"] is None  # under two weeks of history
    assert pl["payoff"] == {"months": 6, "date": (TODAY + timedelta(days=round(6 * goals.DAYS_PER_MONTH))).isoformat()}
    # Whatever the lens, it asks for the cycle's reduction: $600, and it's $275 the wrong way.
    assert e["period"]["start"] == "2026-09-28" and (e["period"]["share_minor"], e["period"]["left_minor"]) == (60_000, 87_500)
    # The chart starts at the statement.
    assert e["history"][0] == {"date": "2026-09-28", "balance_minor": 330_000, "progress_minor": 0}
    # The goals tool says what it means.
    seen = tools.dispatch("goals", {})["goals"][0]
    assert seen["measured_by"].startswith("a card payoff plan") and seen["plan"]["monthly_reduction"] == "600.00"
    assert seen["statement"]["carried_now"] == "2750.00" and seen["balance"] == "3575.00"
    assert seen["plan"]["this_cycle"]["down"] == "-275.00" and seen["down_since_start"] == "-275.00"

    # Paying the statement in full pays it off, even with this month's purchases on the card.
    card.sync(card.conn, card.tok, SyncBatch(accounts=[acct("visa", name="Visa", type="credit", current=400_000)], added=[
        txn("visa", -42_500, date="2026-10-15", merchant="Grocer"),
        txn("visa", 275_000, date="2026-10-20", merchant="Payment", primary="LOAN_PAYMENTS")]))
    snap(db, card.visa, "2026-10-21", 125_000)
    e = goals.evaluate(db, g, D("2026-10-21"))
    assert (e["reached"], e["statement"]["carried_minor"], e["fill"], e["period"]) == (True, 0, 1.0, None)
    done = proactive.goal_alerts(db, at_noon(D("2026-10-21")))
    assert [x.title for x in done] == ["Goal reached"]
    assert db.execute("SELECT text FROM log_entries WHERE id = ?", (done[0].entry_id,)).fetchone()[0] == (
        "**Visa payoff** is done: Visa ••visa is paid off. Paying each statement in full keeps it that way.")

    # The next statement follows one paid in full: still paid off until it's due...
    card.provider.liabilities_for[card.tok] = (
        [acct("visa", name="Visa", type="credit", current=125_000)],
        [ProviderLiability("visa", "credit", 22.9, 3_500, "2026-11-22", 122_500, 275_000, "2026-10-20", {}, "2026-10-28")])
    card.sync(card.conn, card.tok, SyncBatch(accounts=[acct("visa", name="Visa", type="credit", current=125_000)], added=[
        txn("visa", 30_000, date="2026-11-15", merchant="Payment", primary="LOAN_PAYMENTS")]))
    e = goals.evaluate(db, g, D("2026-11-20"))
    assert e["reached"] and e["statement"]["in_grace"]
    # ...and not once it comes due unpaid: it's back to what's owed.
    e = goals.evaluate(db, g, D("2026-11-23"))
    assert (e["reached"], e["measured_minor"], e["progress_minor"]) == (False, 125_000, 205_000)
    # Once its statements have gone stale it still counts from the one it started at, and says so.
    e = goals.evaluate(db, g, D("2027-01-05"))
    assert (e["statement"], e["measure_note"], e["start_balance_minor"]) == (None, goals.CARD_FALLBACK, 330_000)


def test_a_new_statement_says_why_the_card_moved(card):
    db = card.db
    gid = make_goal(db, card.sid, card.alex.id, card.space, TODAY, kind="pay_down", name="Visa payoff",
                    account_id=card.visa, target_minor=0, monthly_minor=60_000)
    assert goals.get(db, card.space, gid)["start_date"] == "2026-09-28"
    # Oct 28's statement: $500 + $50 paid, $800 + $425 charged and $41 of interest since Sep 28.
    card.provider.liabilities_for[card.tok] = (
        [acct("visa", name="Visa", type="credit", current=404_100)],
        [ProviderLiability("visa", "credit", 22.9, 9_900, "2026-11-22", 404_100, 50_000, "2026-10-05", {}, "2026-10-28")])
    card.sync(card.conn, card.tok, SyncBatch(accounts=[acct("visa", name="Visa", type="credit", current=404_100)], added=[
        txn("visa", -42_500, date="2026-10-15", merchant="Grocer"),
        txn("visa", -4_100, date="2026-10-28", merchant=None, description="INTEREST CHARGE", primary="BANK_FEES",
            detailed="BANK_FEES_INTEREST_CHARGE")]))
    out = proactive.goal_alerts(db, at_noon(D("2026-10-29")))
    assert [x.title for x in out] == ["New statement"]
    assert db.execute("SELECT text FROM log_entries WHERE id = ?", (out[0].entry_id,)).fetchone()[0] == (
        "New Visa ••visa statement for **Visa payoff**: $4,041, due Nov 22. Since the Sep 28 statement you paid $550, "
        "$1,225 of new charges went on the card and interest added $41, so it's $741 higher. The plan brings it "
        "down $600 a month: since Sep 28 it's up $741, short of the $600 expected by now.")
    # It counts from where the plan began: the cycle that's over expects $600, the one under way $1,200.
    e = goals.evaluate(db, goals.get(db, card.space, gid), D("2026-10-29"))
    assert e["plan"]["to_date"] == {"since": "2026-09-28", "down_minor": -74_100, "expected_minor": 120_000,
                                    "expected_done_minor": 60_000, "by": "2026-11-28", "cycles": 2}
    assert e["pace"]["status"] == "behind" and e["period"]["left_minor"] == 194_100
    assert proactive.goal_alerts(db, at_noon(D("2026-10-30"))) == []  # once
    # Old news stays quiet.
    assert goals.statement_news(db, goals.get(db, card.space, gid), D("2026-11-05")) is None


def test_a_card_plans_typical_charges_and_funding_order(card):
    db = card.db
    # A month of history: $1,200 of new charges between Sep 12 and Oct 12, for comparing.
    card.sync(card.conn, card.tok, SyncBatch(accounts=[acct("visa", name="Visa", type="credit", current=357_500)], added=[
        txn("visa", -20_000, date="2026-09-12", merchant="Grocer"), txn("visa", -20_000, date="2026-09-20", merchant="Grocer")]))
    assert goals.typical_charges(db, card.visa, TODAY) == round(goals.Fraction(120_000) * goals.DAYS_PER_MONTH / 31)
    visa = make_goal(db, card.sid, card.alex.id, card.space, TODAY, kind="pay_down", name="Visa payoff",
                     account_id=card.visa, target_minor=0, monthly_minor=100_000)
    with pytest.raises(GoalError, match="zero or more"):
        goals.clean(db, card.space, {"goal_id": visa, "monthly_minor": -1}, TODAY)
    # Funding order: pay the Visa off before saving for Lisbon. Lisbon waits: no ask, no pace, no alerts.
    lisbon = make_goal(db, card.sid, card.alex.id, card.space, TODAY, kind="save", name="Lisbon", pool="joint",
                       target_minor=300_000, target_date="2027-03-01") if goals.pool_accounts(db, card.sid, None) else None
    if lisbon is None:  # the card fixture has no checking: save in an account goal instead
        pytest.skip("needs a pool")
    thread = cv.create_thread(db, card.sid, card.alex.id, shared=True)
    tools = tools_for(card, thread)
    out = tools.dispatch("propose_funding_order", {"goal_ids": [visa, lisbon]})
    assert out["summary"] == ("Fund goals in this order: 1. Visa payoff, 2. Lisbon. Each one waits until the ones "
                              "before it are done.")
    proposals.decide(db, out["proposal_id"], card.sam.id, accept=True)
    e = goals.evaluate(db, goals.get(db, card.space, lisbon), TODAY)
    payoff = goals.evaluate(db, goals.get(db, card.space, visa), TODAY)["plan"]["payoff"]["date"]
    assert e["waiting_for"] == {"id": visa, "name": "Visa payoff", "until": payoff}
    assert (e["period"], e["pace"], e["needed"]) == (None, None, None)
    assert goals.evaluate(db, goals.get(db, card.space, visa), TODAY)["waiting_for"] is None
    assert [g["name"] for g in goals.model_view(db, card.space, TODAY) if g.get("waiting_for")] == ["Lisbon"]
    # Paying the Visa off says what's next, and Lisbon stops waiting.
    card.provider.liabilities_for[card.tok] = (
        [acct("visa", name="Visa", type="credit", current=40_000)],
        [ProviderLiability("visa", "credit", 22.9, 0, "2026-11-22", 0, 330_000, "2026-10-20", {}, "2026-10-28")])
    card.sync(card.conn, card.tok, SyncBatch(accounts=[acct("visa", name="Visa", type="credit", current=40_000)], added=[
        txn("visa", 275_000, date="2026-10-20", merchant="Payment", primary="LOAN_PAYMENTS")]))
    done = proactive.goal_alerts(db, at_noon(D("2026-10-21")))
    assert [x.title for x in done] == ["Goal reached"]
    assert db.execute("SELECT text FROM log_entries WHERE id = ?", (done[0].entry_id,)).fetchone()[0].endswith(
        "Next in the funding order: **Lisbon**. Ask Piglet to put the $1,000 a month toward it.")
    assert goals.evaluate(db, goals.get(db, card.space, lisbon), D("2026-10-21"))["waiting_for"] is None


def test_carried_statement_figures_follow_the_goals_visibility(card):
    # A card made private takes its goal (and the statement figures in it) with it.
    db = card.db
    make_goal(db, card.sid, card.alex.id, card.space, TODAY, kind="pay_down", name="Visa payoff",
              account_id=card.visa, target_minor=0)
    set_account_visibility(db, card.visa, card.alex.id, "private")
    assert goals.model_view(db, scope_for(db, Audience(card.sid)), TODAY) == []
    assert goals.model_view(db, scope_for(db, Audience(card.sid, card.sam.id)), TODAY) == []
    mine = goals.model_view(db, scope_for(db, Audience(card.sid, card.alex.id)), TODAY)
    assert mine[0]["statement"]["balance"] == "3300.00" and mine[0]["plan"]["this_cycle"]["paid"] == "550.00"


def test_disconnecting_a_card_deletes_its_statements(card):
    db = card.db
    conn = db.execute("SELECT connection_id FROM accounts WHERE id = ?", (card.visa,)).fetchone()[0]
    purge.delete_connections(db, [conn])
    assert db.execute("SELECT count(*) FROM card_statements").fetchone()[0] == 0


def test_demo_visa_is_a_plan_that_stays_on_track():
    """Every day for two months (month ends, February's short statement month): the Visa's plan is
    counted from a statement, shows its month against the $1,600, is down overall and pays off, never
    with a note or an alert."""
    from piglet import demo
    from piglet.db import connect, migrate
    from piglet.spaces import create_user
    for k in range(60):
        today = D("2027-01-15") + timedelta(days=k)
        db = connect(":memory:")
        migrate(db)
        v = create_user(db, "v@example.com", "V")
        at = at_noon(today, "UTC")
        sid, _ = demo.get_or_create(db, v, at=at)
        r = {x["name"]: x for x in goals.rows(db, scope_for(db, Audience(sid, v.id)), today.strftime("%Y-%m"))}
        visa = r["Pay off the Visa"]
        for lens in ("month", "week"):
            e = goals.evaluate(db, visa, today, lens=lens, history=True)
            pl = e["plan"]
            assert e["statement"] is not None and pl["since_statement"] is not None, today
            assert pl["monthly_minor"] == demo.VISA_PLAN and e["period"]["share_minor"] == pl["to_date"]["expected_minor"], today
            assert e["pace"]["status"] != "behind", (today, lens, pl["to_date"])
            assert e["note"] is None and 0 < e["progress_minor"] < e["total_minor"], today
            assert "date" in pl["payoff"], today
        # The only news is a statement from the last few days.
        assert all(x.title == "New statement" for x in proactive.goal_alerts(db, at)), today


def test_the_api_reports_a_cards_plan_and_its_statement(api):
    db = api.db
    today = piggy_views.space_today(db, api.sid)
    stmt = today - timedelta(days=10)
    conn, tok = api.link(api.alex, "Harbor")
    visa = acct("visa", name="Visa", type="credit", current=150_000)
    api.provider.liabilities_for[tok] = ([visa], [ProviderLiability(
        "visa", "credit", 19.9, 4_000, (stmt + timedelta(days=25)).isoformat(), 120_000, None, None, {},
        stmt.isoformat())])
    api.provider.queue(tok, SyncBatch(accounts=[visa], added=[
        txn("visa", -50_000, date=(stmt + timedelta(days=2)).isoformat(), merchant="Hotel"),
        txn("visa", 20_000, date=(stmt + timedelta(days=3)).isoformat(), merchant="Payment", primary="LOAN_PAYMENTS")]))
    from piglet.sync import sync_connection
    sync_connection(db, api.provider, api.box, conn, today=today)
    card_id = api.account_id("visa")
    gid = make_goal(db, api.sid, api.alex.id, scope_for(db, Audience(api.sid)), today, kind="pay_down",
                    name="Visa payoff", account_id=card_id, target_minor=0)

    async def flow():
        async with api.client(api.sam) as s:
            return (await s.get(f"{api.sp}/piggy-banks/{gid}")).json()
    g = go(flow)["piggy_bank"]["goal"]
    assert (g["measured_minor"], g["balance_minor"], g["start_balance_minor"], g["measure_note"]) == (150_000, 150_000, 120_000, None)
    assert g["statement"]["date"] == stmt.isoformat() and g["statement"]["paid_since_minor"] == 20_000
    assert g["statement"]["carried_minor"] == 100_000 and g["plan"]["since_statement"]["paid_minor"] == 20_000
    assert g["history"][0] == {"date": stmt.isoformat(), "balance_minor": 120_000, "progress_minor": 0}
    assert g["history"][-1]["balance_minor"] == 150_000 and g["note"] is None


@pytest.fixture
def two_cards(card):
    """The card fixture plus a second shared card (an Amex at 27.9%), with its own Sep 20 statement."""
    conn, tok = card.link(card.alex, "Amex")
    amex = acct("amex", name="Amex", type="credit", current=210_000)
    card.provider.liabilities_for[tok] = (
        [amex], [ProviderLiability("amex", "credit", 27.9, 4_000, "2026-10-15", 200_000, None, None, {}, "2026-09-20")])
    card.sync(conn, tok, SyncBatch(accounts=[amex], added=[txn("amex", -10_000, date="2026-10-02", merchant="Cafe")]))
    card.amex = card.account_id("amex")
    set_account_visibility(card.db, card.amex, card.alex.id, "shared")
    card.space = scope_for(card.db, Audience(card.sid))
    return card


def test_one_plan_can_cover_several_cards(two_cards):
    w, db = two_cards, two_cards.db
    thread = cv.create_thread(db, w.sid, w.alex.id, shared=True)
    tools = tools_for(w, thread)
    tools.today = TODAY
    out = tools.dispatch("propose_goal", {"goal_id": "", "kind": "pay_down", "name": "Cards", "account_id": w.visa,
                                          "more_account_ids": [w.amex], "target_amount": 0, "target_date": "",
                                          "count_existing": None, "monthly_amount": 1_000})
    assert out["summary"].startswith("Bring Visa ••visa and Amex ••amex down $1,000 a month until it's paid off "
                                     "(Cards, $5,675 owed now)")
    assert out["summary"].endswith("Extra goes to the card with the highest rate first, with the others' minimums paid.")
    proposals.decide(db, out["proposal_id"], w.sam.id, accept=True)
    g = goals.get(db, w.space, db.execute("SELECT id FROM piggy_banks WHERE kind = 'pay_down'").fetchone()[0])
    # It counts from both statements ($3,300 + $2,000), from the earlier one.
    assert (g["start_balance_minor"], g["start_date"]) == (530_000, "2026-09-20")
    e = goals.evaluate(db, g, TODAY)
    assert (e["balance_minor"], e["progress_minor"], e["account"]) == (567_500, -37_500, "Visa ••visa and Amex ••amex")
    assert [c["account"] for c in e["cards"]] == ["Visa ••visa", "Amex ••amex"] and e["statement"] is None
    assert e["plan"]["focus"] == {"account_id": w.amex, "account": "Amex ••amex", "apr_percent": 27.9}
    assert e["plan"]["cycle"]["statement"] is False  # several cards: by calendar month
    seen = tools.dispatch("goals", {})["goals"][0]
    assert [c["apr"] for c in seen["cards"]] == [22.9, 27.9] and seen["plan"]["extra_goes_to_first"]["apr"] == 27.9
    # A card already in a plan, or a private one, can't join another.
    for bad, msg in (([w.visa], "already has a goal"), ([w.account_id("a-card")], "already has a goal|not found")):
        with pytest.raises(GoalError, match=msg):
            goals.clean(db, w.space, {"goal_id": None, "kind": "pay_down", "name": "X", "account_id": w.amex,
                                      "extra_account_ids": bad, "target_minor": 0}, TODAY)
    # Making one card private takes the plan out of the space's view: it's its owner's now.
    set_account_visibility(db, w.amex, w.alex.id, "private")
    assert goals.model_view(db, scope_for(db, Audience(w.sid)), TODAY) == []
    assert goals.model_view(db, scope_for(db, Audience(w.sid, w.sam.id)), TODAY) == []
    assert goals.audience_of(db, g) == Audience(w.sid, w.alex.id)
    set_account_visibility(db, w.amex, w.alex.id, "shared")
    # Disconnecting either card deletes the plan.
    conn = db.execute("SELECT connection_id FROM accounts WHERE id = ?", (w.amex,)).fetchone()[0]
    purge.delete_connections(db, [conn])
    assert db.execute("SELECT count(*) FROM piggy_banks WHERE kind = 'pay_down'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM goal_accounts").fetchone()[0] == 0


def test_a_goal_can_change_just_for_this_month(card):
    db = card.db
    gid = make_goal(db, card.sid, card.alex.id, card.space, TODAY, kind="pay_down", name="Visa payoff",
                    account_id=card.visa, target_minor=0, monthly_minor=100_000)
    spec = goals.clean(db, card.space, {"goal_id": gid, "monthly_minor": 40_000, "just_this_month": True}, TODAY)
    assert goals.describe(db, spec, TODAY).startswith("Just for October, change Visa payoff: bring Visa ••visa down $400")
    assert goals.describe(db, spec, TODAY).endswith("In November it goes back to $1,000 a month.")
    goals.save(db, card.sid, card.alex.id, spec, TODAY)
    versions = [tuple(r) for r in db.execute("SELECT effective_from, amount_minor FROM piggy_bank_amounts "
                                              "WHERE piggy_bank_id = ? ORDER BY effective_from", (gid,))]
    assert versions == [("2026-09", 100_000), ("2026-10", 40_000), ("2026-11", 100_000)]
    with pytest.raises(GoalError, match="existing goal"):
        goals.clean(db, card.space, {"goal_id": None, "kind": "pay_down", "name": "X", "account_id": card.visa,
                                     "target_minor": 0, "just_this_month": True}, TODAY)
