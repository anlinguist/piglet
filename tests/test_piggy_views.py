"""Per-person piggy bank views: the week and pay period math, pay schedules, detected paydays,
the my_view proposal, and the endpoints. Visibility cases are in test_visibility.py."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from piglet import conversation as cv
from piglet import piggy_banks, piggy_views, proposals
from piglet.categories import ids_by_key
from piglet.piggy_views import PaySchedule, Window, paydays, share, window
from piglet.scope import Audience, scope_for

from .conftest import make_piggy_bank, txn
from .test_agent_tools import tools_for
from .test_chat_api import api, go  # noqa: F401  (the fixture)
from .test_proactive import sync_more

D = date.fromisoformat


# ------------------------------------------------------------------ windows --

def test_week_windows_are_monday_to_sunday_clipped_to_the_month():
    # Thu Oct 1: the week began Mon Sep 28, so October's part is Oct 1-4.
    assert window("week", D("2026-10-01")) == Window("week", D("2026-10-01"), D("2026-10-04"))
    # Tue Sep 29, the same week seen from September: Sep 28-30.
    assert window("week", D("2026-09-29")) == Window("week", D("2026-09-28"), D("2026-09-30"))
    # Mon Oct 19 to Sun Oct 25; Sat Oct 31 ends the month mid-week (Oct 26-31).
    assert window("week", D("2026-10-19")) == Window("week", D("2026-10-19"), D("2026-10-25"))
    assert window("week", D("2026-10-25")) == Window("week", D("2026-10-19"), D("2026-10-25"))
    assert window("week", D("2026-10-31")) == Window("week", D("2026-10-26"), D("2026-10-31"))
    assert window("month", D("2026-10-19")) == Window("month", D("2026-10-01"), D("2026-10-31"))


def test_paydays_for_each_cadence():
    every_other_friday = PaySchedule("biweekly", D("2026-10-09"), None)
    assert paydays(every_other_friday, D("2026-10-19")) == (D("2026-10-09"), D("2026-10-23"))
    assert paydays(every_other_friday, D("2026-10-23")) == (D("2026-10-23"), D("2026-11-06"))
    # An anchor in the future works the same way.
    assert paydays(PaySchedule("biweekly", D("2026-12-04"), None), D("2026-10-19")) == (D("2026-10-09"), D("2026-10-23"))
    assert paydays(PaySchedule("weekly", D("2026-10-02"), None), D("2026-10-19")) == (D("2026-10-16"), D("2026-10-23"))
    semi = PaySchedule("semimonthly", D("2026-09-01"), 15)
    assert paydays(semi, D("2026-10-19")) == (D("2026-10-15"), D("2026-11-01"))
    assert paydays(semi, D("2026-10-01")) == (D("2026-10-01"), D("2026-10-15"))
    # The 31st is the last day of a shorter month.
    end = PaySchedule("monthly", D("2026-08-31"), None)
    assert paydays(end, D("2026-10-19")) == (D("2026-09-30"), D("2026-10-31"))
    assert paydays(end, D("2027-02-27")) == (D("2027-01-31"), D("2027-02-28"))
    assert paydays(PaySchedule("semimonthly", D("2026-10-15"), 31), D("2026-11-20")) == (D("2026-11-15"), D("2026-11-30"))


def test_pay_period_windows_are_clipped_to_the_month():
    # Paid the 25th: on Oct 3 the period began Sep 25, so October's part is Oct 1-24.
    w = window("pay_period", D("2026-10-03"), PaySchedule("monthly", D("2026-07-25"), None))
    assert (w.start, w.end, w.next_payday) == (D("2026-10-01"), D("2026-10-24"), D("2026-10-25"))
    # 1st and 15th: on Oct 19 the period runs to the end of October (next payday Nov 1).
    w = window("pay_period", D("2026-10-19"), PaySchedule("semimonthly", D("2026-10-01"), 15))
    assert (w.start, w.end, w.next_payday) == (D("2026-10-15"), D("2026-10-31"), D("2026-11-01"))
    # Every other Friday, paid Oct 30: Oct 30-31 in October.
    w = window("pay_period", D("2026-10-30"), PaySchedule("biweekly", D("2026-10-16"), None))
    assert (w.start, w.end, w.next_payday) == (D("2026-10-30"), D("2026-10-31"), D("2026-11-13"))
    with pytest.raises(piggy_views.ViewError):
        window("pay_period", D("2026-10-30"))


# --------------------------------------------------------------------- math --

def test_share_spreads_what_was_left_over_the_days_left():
    # First day of the month, week Oct 1-4: 4 of October's 31 days of $310 = $40.
    w = Window("week", D("2026-10-01"), D("2026-10-04"))
    assert share(31_000, 0, 1_500, w) == {"share_minor": 4_000, "spent_minor": 1_500, "left_minor": 2_500}
    # Mid-month: $100 spent before Oct 19 leaves $210 over 13 days; this week has 7 of them.
    w = Window("week", D("2026-10-19"), D("2026-10-25"))
    assert share(31_000, 10_000, 10_000, w)["share_minor"] == 21_000 * 7 // 13
    # The last stretch of the month gets everything left.
    w = Window("week", D("2026-10-26"), D("2026-10-31"))
    assert share(31_000, 25_000, 31_000, w) == {"share_minor": 6_000, "spent_minor": 6_000, "left_minor": 0}
    # Overspent before the window: nothing to spend, and anything spent is over.
    assert share(31_000, 35_000, 37_000, w) == {"share_minor": 0, "spent_minor": 2_000, "left_minor": -2_000}
    # Exactly nothing left: a share of zero.
    assert share(31_000, 31_000, 31_000, w) == {"share_minor": 0, "spent_minor": 0, "left_minor": 0}
    # Refunds bring spending down, never below zero (like the month).
    assert share(31_000, 1_000, -4_000, w) == {"share_minor": 30_000, "spent_minor": -1_000, "left_minor": 31_000}


def test_spending_each_share_uses_exactly_the_monthly_budget():
    """Week by week through October (31 days, five partial and full weeks): spend each week's
    share, and the month ends with exactly nothing left."""
    available, spent, day = 41_234, 0, D("2026-10-01")
    shares = []
    while day.month == 10:
        w = window("week", day)
        s = share(available, spent, spent, w)["share_minor"]
        shares.append(s)
        spent += s
        day = w.end + timedelta(days=1)
    assert len(shares) == 5 and sum(shares) == available == spent


# ------------------------------------------------------------ in the space --

def status_as(home, user, view, today, month="2026-10"):
    scope = scope_for(home.db, Audience(home.sid))
    st = piggy_banks.status(home.db, scope, month)
    return piggy_views.apply(home.db, scope, user.id, st, view, today)


def by_name(out):
    return {r["name"]: r for r in out["piggy_banks"]}


def dining(home, amount, day, **kw):
    return sync_more(home, "joint", txn("joint", -amount, merchant="Bistro", primary="FOOD_AND_DRINK", date=day, **kw))


def test_week_view_of_the_space_budget(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    dining(home, 10_000, "2026-10-05")
    dining(home, 3_000, "2026-10-19")
    dining(home, 500, "2026-10-26")      # after this week: not in it
    today = D("2026-10-21")              # Wednesday; the week is Oct 19-25
    out = status_as(home, home.alex, "week", today)
    eo = by_name(out)["Eating out"]
    assert eo["left_minor"] == 31_000 - 13_500  # the month's numbers are still there
    assert eo["view"] == {"lens": "week", "start": "2026-10-19", "end": "2026-10-25", "days_left": 5,
                          "next_payday": None, "share_minor": 21_000 * 7 // 13, "spent_minor": 3_000,
                          "left_minor": 21_000 * 7 // 13 - 3_000}
    assert out["view"] == {"requested": "week", "saved": False, "lens": "week", "today": "2026-10-21",
                           "needs_pay_schedule": False, "start": "2026-10-19", "end": "2026-10-25",
                           "days_left": 5, "next_payday": None}
    # Month: today's numbers, no window.
    month = status_as(home, home.alex, "month", today)
    assert by_name(month)["Eating out"]["view"] is None and month["view"]["lens"] == "month"
    # Another month always shows by month.
    assert status_as(home, home.alex, "week", today, "2026-09")["view"]["lens"] == "month"
    with pytest.raises(piggy_views.ViewError):
        status_as(home, home.alex, "fortnight", today)


def test_week_view_follows_sorting_left_out_purchases_moves_and_removal(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    fun = make_piggy_bank(db, home.sid, home.alex.id, "Fun", 31_000, category_ids=[cats["dining"]])
    food = make_piggy_bank(db, home.sid, home.alex.id, "Food", 31_000, category_ids=[cats["dining"]])
    today = D("2026-10-21")
    dining(home, 2_000, "2026-10-20", id="d1")
    # Dining is shared between them: waiting to be sorted, it counts nowhere.
    assert {n: r["view"]["spent_minor"] for n, r in by_name(status_as(home, home.alex, "week", today)).items()} == \
        {"Fun": 0, "Food": 0}
    tid = db.execute("SELECT id FROM transactions WHERE provider_txn_id = 'd1'").fetchone()["id"]
    scope = scope_for(db, Audience(home.sid, home.alex.id))
    piggy_banks.sort(db, scope, home.alex.id, tid, fun)
    assert by_name(status_as(home, home.alex, "week", today))["Fun"]["view"]["spent_minor"] == 2_000
    piggy_banks.set_excluded(db, scope, home.alex.id, [tid], True)
    assert by_name(status_as(home, home.alex, "week", today))["Fun"]["view"]["spent_minor"] == 0
    # A move this month changes what's left, so this week's share.
    before = by_name(status_as(home, home.alex, "week", today))["Fun"]["view"]["share_minor"]
    piggy_banks.move(db, home.sid, home.sam.id, month="2026-10", from_id=food, to_id=fun, amount_minor=1_300)
    after = by_name(status_as(home, home.alex, "week", today))
    assert after["Fun"]["view"]["share_minor"] == 32_300 * 7 // 13 > before
    assert after["Food"]["view"]["share_minor"] == 29_700 * 7 // 13
    # Removed from next month: still here this month. Removed from this month: gone.
    extra = make_piggy_bank(db, home.sid, home.alex.id, "Extra", 5_000)
    piggy_banks.remove(db, home.sid, home.alex.id, food, "2026-11")
    piggy_banks.remove(db, home.sid, home.alex.id, extra, "2026-10")
    assert set(by_name(status_as(home, home.alex, "week", today))) == {"Fun", "Food"}


def test_a_piggy_bank_started_this_month_counts_from_the_first(home):
    """Piggy banks start by month: one set up on the 21st has its whole amount from the 1st, and
    what its categories spent before then counts as before the window."""
    db, cats = home.db, ids_by_key(home.db, home.sid)
    dining(home, 4_000, "2026-10-02")
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    eo = by_name(status_as(home, home.alex, "week", D("2026-10-21")))["Eating out"]["view"]
    assert (eo["share_minor"], eo["spent_minor"]) == (27_000 * 7 // 13, 0)
    # First day of the month: no "before", and 4 of 31 days.
    eo = by_name(status_as(home, home.alex, "week", D("2026-10-01")))["Eating out"]["view"]
    assert (eo["start"], eo["end"], eo["share_minor"], eo["spent_minor"]) == ("2026-10-01", "2026-10-04", 4_000, 4_000)


def save_views(home, user, payload):
    piggy_views.save(home.db, home.sid, user.id, {"default": None, "items": [], "pay_schedule": None, **payload})


def test_mine_mixes_lenses_and_needs_a_pay_schedule_for_pay_periods(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    eo = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 62_000, category_ids=[cats["groceries"]])
    today = D("2026-10-21")
    # No saved views: "mine" is by month.
    assert status_as(home, home.alex, "mine", today)["view"] == {
        "requested": "mine", "saved": False, "lens": "month", "today": "2026-10-21", "needs_pay_schedule": False}
    save_views(home, home.alex, {"items": [{"piggy_bank_id": eo, "lens": "week"}]})
    out = status_as(home, home.alex, "mine", today)
    assert out["view"]["lens"] == "mixed" and out["view"]["saved"] is True
    assert by_name(out)["Eating out"]["view"]["lens"] == "week" and by_name(out)["Groceries"]["view"] is None
    # Sam's view is untouched.
    assert status_as(home, home.sam, "mine", today)["view"]["lens"] == "month"
    # A pay period default without a schedule can't be saved; with one, it applies.
    with pytest.raises(piggy_views.ViewError):
        save_views(home, home.alex, {"default": "pay_period"})
    save_views(home, home.alex, {"default": "pay_period",
                                 "pay_schedule": {"cadence": "biweekly", "anchor": "2026-10-09", "second_day": None}})
    out = status_as(home, home.alex, "mine", today)
    g = by_name(out)["Groceries"]["view"]
    assert (g["lens"], g["start"], g["end"], g["next_payday"]) == ("pay_period", "2026-10-09", "2026-10-22", "2026-10-23")
    # Groceries spent $60 on Oct 3, before the period: $620 - $60 over Oct 9-31 (23 days), 14 of them.
    assert (g["share_minor"], g["spent_minor"]) == (56_000 * 14 // 23, 0)
    assert by_name(out)["Eating out"]["view"]["lens"] == "week"
    # "lens default" clears one back to the default.
    save_views(home, home.alex, {"items": [{"piggy_bank_id": eo, "lens": "default"}]})
    assert status_as(home, home.alex, "mine", today)["view"]["lens"] == "pay_period"


def test_detected_paydays(home):
    pay = lambda d, a=250_000: txn("joint", a, merchant="Acme Payroll", primary="INCOME", date=d)  # noqa: E731
    sync_more(home, "joint", *(pay(d) for d in ("2026-08-14", "2026-08-28", "2026-09-11", "2026-09-25", "2026-10-09")))
    sync_more(home, "joint", *(txn("joint", 90_000, merchant="Side Gig", primary="INCOME", date=d)
                               for d in ("2026-08-01", "2026-08-15", "2026-09-01", "2026-09-15", "2026-10-01",
                                         "2026-10-15")))
    found = piggy_views.detect_paydays(home.db, scope_for(home.db, Audience(home.sid)), D("2026-10-19"))
    got = {f["source"]: (f["suggested_schedule"], f["described"], f["next_payday"]) for f in found}
    assert got == {
        "Acme Payroll": ({"cadence": "biweekly", "anchor": "2026-10-09", "second_day": None},
                         "every other Friday from Oct 9", "2026-10-23"),
        "Side Gig": ({"cadence": "semimonthly", "anchor": "2026-10-01", "second_day": 15},
                     "the 1st and 15th of each month", "2026-11-01")}


# ------------------------------------------------------------- proposals --

def test_propose_my_view_belongs_to_the_person_who_asked(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    eo = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    g = make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 62_000, category_ids=[cats["groceries"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Fun", 10_000)
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, shared)
    tools.requester_id, tools.today = home.alex.id, D("2026-10-19")
    seen = tools.dispatch("my_view", {})
    assert seen["default_lens"] == "month" and seen["pay_schedule"] is None
    assert [(b["name"], b["lens"]) for b in seen["piggy_banks"]] == [("Eating out", "month"), ("Groceries", "month"),
                                                                    ("Fun", "month")]
    assert seen["this_week"] == {"start": "2026-10-19", "end": "2026-10-25"}
    assert "shared" in seen["note"]
    out = tools.dispatch("propose_my_view", {"default_lens": "", "pay_schedule": {
        "cadence": "biweekly", "anchor_date": "2026-10-23", "second_day": 0}, "piggy_banks": [
        {"piggy_bank_id": g, "lens": "week"}, {"piggy_bank_id": eo, "lens": "week"}]})
    assert out["summary"] == ("Your view: Eating out, Groceries by week; everything else by month. "
                              "Pay schedule: every other Friday from Oct 23.")
    assert out["for_user_id"] == home.alex.id
    # Nothing until Alex accepts, and Sam can't.
    assert piggy_views.saved_views(db, home.sid, home.alex.id) == {}
    with pytest.raises(proposals.AccessError, match="for Alex to decide"):
        proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    with pytest.raises(proposals.AccessError):
        proposals.decide(db, out["proposal_id"], home.sam.id, accept=False)
    done = proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    assert done["status"] == "accepted" and done["for_user_id"] == home.alex.id
    assert piggy_views.saved_views(db, home.sid, home.alex.id) == {eo: "week", g: "week"}
    assert piggy_views.saved_views(db, home.sid, home.sam.id) == {}
    assert piggy_views.pay_schedule(db, home.alex.id) == PaySchedule("biweekly", D("2026-10-23"), None)
    # Personal: no note in the space log.
    assert db.execute("SELECT count(*) FROM log_entries WHERE label = 'my_view'").fetchone()[0] == 0
    # Every piggy bank by pay period, now that there's a schedule.
    out = tools.dispatch("propose_my_view", {"default_lens": "pay_period", "pay_schedule": None, "piggy_banks": [
        {"piggy_bank_id": eo, "lens": "default"}, {"piggy_bank_id": g, "lens": "default"}]})
    assert out["summary"] == "Your view: every piggy bank by pay period."


def test_propose_my_view_checks_its_arguments(home):
    db, cats = home.db, ids_by_key(home.db, home.sid)
    eo = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    mine = cv.create_thread(db, home.sid, home.sam.id, shared=False)
    tools = tools_for(home, mine)
    tools.today = D("2026-10-19")
    base = {"default_lens": "", "pay_schedule": None, "piggy_banks": []}
    from piglet.agent_tools import ToolError
    with pytest.raises(ToolError, match="replying to someone"):  # a log turn, or no requester
        tools.dispatch("propose_my_view", {**base, "default_lens": "week"})
    tools.requester_id = home.alex.id  # not the person whose private thread this is
    with pytest.raises(ToolError, match="replying to someone"):
        tools.dispatch("my_view", {})
    tools.requester_id = home.sam.id
    for bad, msg in (({}, "at least one"), ({"default_lens": "fortnight"}, "default_lens"),
                     ({"default_lens": "pay_period"}, "needs a pay schedule"),
                     ({"piggy_banks": [{"piggy_bank_id": "pig_nope", "lens": "week"}]}, "piggy_bank_id"),
                     ({"piggy_banks": [{"piggy_bank_id": eo, "lens": "week"}] * 2}, "twice"),
                     ({"pay_schedule": {"cadence": "semimonthly", "anchor_date": "2026-10-01", "second_day": 0}},
                      "second_day"),
                     ({"pay_schedule": {"cadence": "biweekly", "anchor_date": "2020-01-03", "second_day": 0}},
                      "within about a year")):
        with pytest.raises(ToolError, match=msg):
            tools.dispatch("propose_my_view", {**base, **bad})
    out = tools.dispatch("propose_my_view", {**base, "pay_schedule": {
        "cadence": "semimonthly", "anchor_date": "2026-10-01", "second_day": 15}})
    assert out["summary"] == ("Your view: every piggy bank by month. "
                              "Pay schedule: the 1st and 15th of each month.")


def test_leaving_removes_your_views_and_deleting_your_account_your_pay_schedule(home):
    from piglet import purge
    db, cats = home.db, ids_by_key(home.db, home.sid)
    eo = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    for u in (home.alex, home.sam):
        save_views(home, u, {"items": [{"piggy_bank_id": eo, "lens": "week"}],
                             "pay_schedule": {"cadence": "monthly", "anchor": "2026-10-01", "second_day": None}})
    purge.remove_member(db, home.provider, home.box, home.sid, home.sam.id, home.sam.id)
    assert piggy_views.saved_views(db, home.sid, home.sam.id) == {}
    assert piggy_views.saved_views(db, home.sid, home.alex.id) == {eo: "week"}
    purge.delete_account(db, home.provider, home.box, home.sam.id)
    assert piggy_views.pay_schedule(db, home.sam.id) is None
    purge.delete_account(db, home.provider, home.box, home.alex.id)  # alone now: deletes the space
    assert db.execute("SELECT count(*) FROM piggy_bank_views").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pay_schedules").fetchone()[0] == 0


# --------------------------------------------------------------------- API --

def test_piggy_bank_endpoints_take_a_view(api):
    db, cats = api.db, ids_by_key(api.db, api.sid)
    eo = make_piggy_bank(db, api.sid, api.alex.id, "Eating out", 31_000, category_ids=[cats["dining"]])
    save_views(api, api.alex, {"items": [{"piggy_bank_id": eo, "lens": "week"}]})
    today = piggy_views.space_today(db, api.sid)
    month = today.strftime("%Y-%m")

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            mine = (await a.get(f"{api.sp}/piggy-banks?view=mine")).json()
            week = (await s.get(f"{api.sp}/piggy-banks?view=week")).json()
            sams = (await s.get(f"{api.sp}/piggy-banks?view=mine")).json()
            plain = (await a.get(f"{api.sp}/piggy-banks")).json()
            bad = await a.get(f"{api.sp}/piggy-banks?view=decade")
            one = (await a.get(f"{api.sp}/piggy-banks/{eo}?month={month}&view=mine")).json()
            return mine, week, sams, plain, bad, one
    mine, week, sams, plain, bad, one = go(flow)
    assert mine["month"] == month and mine["view"]["saved"] is True and mine["view"]["lens"] == "week"
    assert mine["piggy_banks"][0]["view"]["lens"] == "week"
    assert mine["piggy_banks"][0]["view"] == week["piggy_banks"][0]["view"]  # the same window and share
    assert sams["view"]["saved"] is False and sams["view"]["lens"] == "month"
    assert plain["view"]["requested"] == "month" and plain["piggy_banks"][0]["view"] is None
    assert bad.status_code == 400
    assert one["piggy_bank"]["view"]["lens"] == "week" and one["view"]["lens"] == "week"


# -------------------------------------------------------------------- order --

def _pigs(api, *names):
    cats = ids_by_key(api.db, api.sid)
    keys = ("groceries", "dining", "entertainment", "shopping")
    return [make_piggy_bank(api.db, api.sid, api.alex.id, n, 10_000, category_ids=[cats[k]]) for n, k in zip(names, keys)]


def test_your_order_puts_the_ones_you_placed_first_and_new_ones_after_in_the_space_order(api):
    db = api.db
    g, e, f = _pigs(api, "Groceries", "Eating out", "Fun")
    rows = [{"id": i} for i in (g, e, f)]
    assert piggy_views.in_order(db, api.sid, api.alex.id, rows) == rows  # nothing placed: the space's order
    piggy_views.save_order(db, api.sid, api.alex.id, [f, g], "2026-10")
    assert [r["id"] for r in piggy_views.in_order(db, api.sid, api.alex.id, rows)] == [f, g, e]
    # A new piggy bank (the space puts it after the others) and a space-wide reorder by proposal:
    # yours stay as you placed them; the unplaced ones follow in the space's order.
    (n,) = _pigs(api, "Gifts")
    db.execute("UPDATE piggy_banks SET position = CASE id WHEN ? THEN 0 WHEN ? THEN 1 ELSE 5 END", (n, e))
    st = piggy_banks.status(db, scope_for(db, Audience(api.sid)), "2026-10")
    assert [r["name"] for r in st["piggy_banks"]][:2] == ["Gifts", "Eating out"]
    assert [r["id"] for r in piggy_views.in_order(db, api.sid, api.alex.id, st["piggy_banks"])] == [f, g, n, e]
    # A removed piggy bank you'd placed just isn't there.
    piggy_banks.remove(db, api.sid, api.alex.id, f, "2026-10")
    st = piggy_banks.status(db, scope_for(db, Audience(api.sid)), "2026-10")
    assert [r["id"] for r in piggy_views.in_order(db, api.sid, api.alex.id, st["piggy_banks"])] == [g, n, e]


def test_saving_an_order_checks_the_ids(api):
    db = api.db
    g, e = _pigs(api, "Groceries", "Eating out")
    piggy_banks.remove(db, api.sid, api.alex.id, e, "2026-10")
    for bad, msg in (([], "list"), ("pig_x", "list"), ([g, g], "once"), ([e], "unknown"),
                     (["pig_01JABCDEFGHJKMNPQRSTVWXYZ0"], "unknown"), (["usr_01JABCDEFGHJKMNPQRSTVWXYZ0"], "pig")):
        with pytest.raises(ValueError, match=msg):
            piggy_views.save_order(db, api.sid, api.alex.id, bad, "2026-10")
    assert piggy_views.saved_order(db, api.sid, api.alex.id) == []


def test_the_order_endpoint_saves_only_your_order(api):
    db = api.db
    g, e, f = _pigs(api, "Groceries", "Eating out", "Fun")

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            put = await a.put(f"{api.sp}/piggy-banks/order", json={"ids": [f, e, g]})
            mine = (await a.get(f"{api.sp}/piggy-banks")).json()
            week = (await a.get(f"{api.sp}/piggy-banks?view=week")).json()
            sams = (await s.get(f"{api.sp}/piggy-banks")).json()
            unknown = await a.put(f"{api.sp}/piggy-banks/order", json={"ids": [g, "pig_01JABCDEFGHJKMNPQRSTVWXYZ0"]})
            no_origin = await a.put(f"{api.sp}/piggy-banks/order", json={"ids": [g]}, headers={"origin": "https://evil.test"})
            ignored = await s.put(f"{api.sp}/piggy-banks/order", json={"ids": [e, g, f], "user_id": api.alex.id})
            after = (await a.get(f"{api.sp}/piggy-banks")).json()
            return put, mine, week, sams, unknown, no_origin, ignored, after
    put, mine, week, sams, unknown, no_origin, ignored, after = go(flow)
    assert put.status_code == 200 and put.json()["ids"] == [f, e, g]
    assert [p["id"] for p in mine["piggy_banks"]] == [f, e, g] == [p["id"] for p in week["piggy_banks"]]
    assert [p["id"] for p in sams["piggy_banks"]] == [g, e, f]  # Sam still sees the space's order
    assert unknown.status_code == 400 and no_origin.status_code == 403
    # Sam's save (a user_id in the body means nothing) changes Sam's order, never Alex's.
    assert ignored.status_code == 200 and [p["id"] for p in after["piggy_banks"]] == [f, e, g]
    assert piggy_views.saved_order(db, api.sid, api.sam.id) == [e, g, f]
    # The space's order (what Piglet lists) never moved.
    assert [r["id"] for r in db.execute("SELECT id FROM piggy_banks WHERE space_id = ? ORDER BY position",
                                        (api.sid,))] == [g, e, f]


def test_leaving_or_deleting_your_account_removes_your_order(home):
    from piglet import purge
    db, cats = home.db, ids_by_key(home.db, home.sid)
    g = make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 10_000, category_ids=[cats["groceries"]])
    e = make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 10_000, category_ids=[cats["dining"]])
    for u in (home.alex, home.sam):
        piggy_views.save_order(db, home.sid, u.id, [e, g], "2026-10")
    purge.remove_member(db, home.provider, home.box, home.sid, home.sam.id, home.sam.id)
    assert piggy_views.saved_order(db, home.sid, home.sam.id) == []
    assert piggy_views.saved_order(db, home.sid, home.alex.id) == [e, g]
    purge.delete_account(db, home.provider, home.box, home.alex.id)  # alone now: deletes the space
    assert db.execute("SELECT count(*) FROM piggy_bank_order").fetchone()[0] == 0
