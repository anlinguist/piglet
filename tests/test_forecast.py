"""The cash-flow forecast (forecast.py): checking day by day from paychecks, bills, card payments
and everyday spending; what's safe to spend before payday; the short-balance alert. Who sees what:
the space's forecast is its shared checking and cards only."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from piglet import conversation as cv
from piglet import forecast, proactive
from piglet.providers.base import ProviderLiability, SyncBatch
from piglet.scope import Audience, scope_for
from piglet.spaces import set_account_visibility
from piglet.agent_tools import ToolError
import pytest

from .conftest import TODAY, acct, txn
from .test_agent_tools import tools_for


def _history(checking: str = "joint"):
    """Six months on the checking account: paid on the 1st and 15th, rent on the 3rd, groceries."""
    out = []
    for m in range(4, 10):
        for d in (1, 15):
            out.append(txn(checking, 300_000, merchant="Acme Payroll", primary="INCOME", detailed="INCOME_WAGES",
                           date=f"2026-{m:02d}-{d:02d}"))
        out.append(txn(checking, -400_000, merchant="Oak Apartments", primary="RENT_AND_UTILITIES",
                       detailed="RENT_AND_UTILITIES_RENT", date=f"2026-{m:02d}-03"))
        out.append(txn(checking, -45_000, merchant="Grocer", primary="FOOD_AND_DRINK",
                       detailed="FOOD_AND_DRINK_GROCERIES", date=f"2026-{m:02d}-20"))
    out.append(txn(checking, 300_000, merchant="Acme Payroll", primary="INCOME", detailed="INCOME_WAGES", date="2026-10-01"))
    out.append(txn(checking, -400_000, merchant="Oak Apartments", primary="RENT_AND_UTILITIES",
                   detailed="RENT_AND_UTILITIES_RENT", date="2026-10-03"))
    return out


def setup(home, balance=150_000):
    conn, tok = home.link(home.alex, "Harbor")
    visa = acct("visa", name="Visa", type="credit", current=90_000)
    home.provider.liabilities_for[tok] = ([visa], [ProviderLiability(
        "visa", "credit", 22.9, 4_000, "2026-10-25", 80_000, None, None, {}, "2026-09-30")])
    home.sync(conn, tok, SyncBatch(accounts=[acct("checking", name="Checking", current=balance), visa],
                                   added=_history("checking")))
    for pid in ("checking", "visa"):
        set_account_visibility(home.db, home.account_id(pid), home.alex.id, "shared")
    # The fixture's joint account has no history; leave it out of the budget.
    home.db.execute("UPDATE accounts SET include_in_budget = 0 WHERE id = ?", (home.account_id("joint"),))
    return conn, tok


def test_forecast_until_payday(home):
    setup(home)
    f = forecast.forecast(home.db, scope_for(home.db, Audience(home.sid)), TODAY)
    assert f["accounts"] == ["Checking ••king"] and f["start_minor"] == 150_000
    kinds = {(e["kind"], e["label"], e["date"]) for e in f["events"]}
    assert ("income", "Acme Payroll", "2026-10-15") in kinds and ("bill", "Oak Apartments", "2026-11-03") in kinds
    card = next(e for e in f["events"] if e["kind"] == "card")
    # What's left of the $800 statement (nothing paid on it yet, no history of payments: all of it).
    assert (card["label"], card["date"], card["amount_minor"]) == ("Visa ••visa payment", "2026-10-25", -80_000)
    assert f["next_payday"] == "2026-10-15"
    # Until the 15th: $1,500 less three days of everyday groceries.
    per_day = f["everyday_per_day_minor"]
    assert per_day > 0 and f["safe_to_spend_minor"] == 150_000 - 2 * per_day and f["short"] is None


def test_running_short_says_so_once(home):
    setup(home, balance=30_000)
    db = home.db
    at = datetime(2026, 10, 20, 9, 30, tzinfo=ZoneInfo("America/Denver")).timestamp()
    f = forecast.forecast(db, scope_for(db, Audience(home.sid)), date(2026, 10, 20))
    assert f["short"] is not None and f["safe_to_spend_minor"] == 0
    out = proactive.forecast_alerts(db, at)
    assert [x.title for x in out] == ["Money could run short"]
    text = db.execute("SELECT text FROM log_entries WHERE id = ?", (out[0].entry_id,)).fetchone()[0]
    assert text.startswith("Heads up: Checking ••king could run about $") and "Visa ••visa payment $800 (Oct 25)" in text
    assert proactive.forecast_alerts(db, at + 3600 * 24) == []  # once per pay period


def test_the_space_forecast_is_shared_checking_only(home):
    setup(home)
    db = home.db
    set_account_visibility(db, home.account_id("checking"), home.alex.id, "private")
    assert forecast.forecast(db, scope_for(db, Audience(home.sid)), TODAY) is None
    assert forecast.forecast(db, scope_for(db, Audience(home.sid, home.sam.id)), TODAY) is None
    mine = forecast.forecast(db, scope_for(db, Audience(home.sid, home.alex.id)), TODAY)
    assert mine["accounts"] == ["Checking ••king"]
    # Piglet's tool in Alex's private conversation sees it; in a shared one it doesn't.
    private = cv.create_thread(db, home.sid, home.alex.id, shared=False)
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tp, ts = tools_for(home, private), tools_for(home, shared)
    tp.today = ts.today = TODAY
    assert tp.dispatch("forecast", {})["next_payday"] == "2026-10-15"
    assert "note" in ts.dispatch("forecast", {})


def test_a_weekend_payday_lands_the_friday_before(home):
    """Paid on the 1st and 15th: Nov 1, 2026 is a Sunday, so that paycheck lands Friday Oct 30."""
    setup(home)
    f = forecast.forecast(home.db, scope_for(home.db, Audience(home.sid)), date(2026, 10, 20))
    pay = [e["date"] for e in f["events"] if e["kind"] == "income"]
    assert pay[:2] == ["2026-10-30", "2026-11-13"]  # Nov 15 is a Sunday too
    assert f["next_payday"] == "2026-10-30"


def test_one_paycheck_whose_bank_name_changed_counts_once(home):
    """"WRITER PAYROLL PPD ID: 91..." until August, then "WRITER INC PAYROLL PPD ID: 91...": one
    paycheck, under its newer, cleaned-up name."""
    conn, tok = home.link(home.alex, "Harbor")
    # As on the real account: the old name's last paycheck came a day early (Aug 15 was a Saturday),
    # so its detected days are the 14th and 30th, not the 15th and 30th.
    days = [(m, d) for m in range(5, 11) for d in (15, 30) if (m, d) not in ((10, 30), (8, 15))] + [(8, 14)]
    pays = [txn("checking", 600_000, merchant=None, description=("WRITER PAYROLL PPD ID: 9117571000" if (m, d) <= (8, 14)
                else "WRITER INC PAYROLL PPD ID: 9117571000"), primary="INCOME", detailed="INCOME_WAGES",
                date=f"2026-{m:02d}-{d:02d}") for m, d in sorted(days)]
    home.sync(conn, tok, SyncBatch(accounts=[acct("checking", name="Checking", current=100_000)], added=pays))
    set_account_visibility(home.db, home.account_id("checking"), home.alex.id, "shared")
    f = forecast.forecast(home.db, scope_for(home.db, Audience(home.sid)), TODAY)
    incomes = [(e["date"], e["label"]) for e in f["events"] if e["kind"] == "income"]
    assert incomes[:2] == [("2026-10-15", "Writer Inc Payroll"), ("2026-10-30", "Writer Inc Payroll")]


def test_what_people_tell_piglet_changes_the_forecast(home, frozen_today):
    """expected.py: a paycheck's new amount over a stretch, and money on a day, proposed by Piglet and
    accepted by a member; private ones stay with their person."""
    from piglet import expected, proposals
    setup(home)
    db = home.db
    shared = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, shared)
    tools.today = TODAY
    assert [p["source"] for p in tools.dispatch("forecast", {})["paychecks"]] == ["Acme Payroll"]
    out = tools.dispatch("propose_expected_money", {"kind": "paycheck", "source": "Acme Payroll", "label": "",
                                                    "amount": 3_400, "starts": "2026-11-01", "ends": "2026-12-31"})
    assert out["summary"] == ("Expect Acme Payroll to be $3,400 a paycheck from Nov 1, 2026 through Dec 31, 2026, "
                              "in the forecast.")
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    out = tools.dispatch("propose_expected_money", {"kind": "one_time", "source": "", "label": "Q3 commission",
                                                    "amount": 4_000, "starts": "2026-11-20", "ends": ""})
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    for bad, msg in (({"kind": "paycheck", "source": "Nope", "amount": 1}, "one of the paychecks"),
                     ({"kind": "one_time", "label": "Old", "amount": 1, "starts": "2026-01-01"}, "today or later")):
        with pytest.raises(ToolError, match=msg):
            tools.dispatch("propose_expected_money", {"source": "", "label": "", "starts": "2026-11-01", "ends": "", **bad})
    f = forecast.forecast(db, scope_for(db, Audience(home.sid)), TODAY)
    pay = {e["date"]: (e["amount_minor"], e.get("expected")) for e in f["events"] if e["kind"] == "income"}
    assert pay["2026-10-15"] == (300_000, None) and pay["2026-10-30"] == (340_000, True)  # Nov 1 is a Sunday
    assert pay["2026-11-13"] == (340_000, True)
    told = [e for e in f["events"] if e["kind"] == "expected"]
    assert [(e["date"], e["label"], e["amount_minor"]) for e in told] == [("2026-11-20", "Q3 commission", 400_000)]
    # A private one is only in its person's forecast.
    private = cv.create_thread(db, home.sid, home.alex.id, shared=False)
    tp = tools_for(home, private)
    tp.today = TODAY
    out = tp.dispatch("propose_expected_money", {"kind": "one_time", "source": "", "label": "My bonus", "amount": 1_000,
                                                 "starts": "2026-11-02", "ends": ""})
    assert out["summary"].endswith("Only you will see it.")
    proposals.decide(db, out["proposal_id"], home.alex.id, accept=True)
    labels = lambda aud: {e["label"] for e in forecast.forecast(db, scope_for(db, aud), TODAY)["events"]}  # noqa: E731
    assert "My bonus" not in labels(Audience(home.sid)) and "My bonus" in labels(Audience(home.sid, home.alex.id))
    # Removing one takes it out.
    eid = next(x["id"] for x in tools.dispatch("forecast", {})["told"] if x["label"] == "Q3 commission")
    out = tools.dispatch("propose_remove_expected_money", {"expected_id": eid})
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    assert "Q3 commission" not in labels(Audience(home.sid))
    assert expected.active(db, Audience(home.sid, home.sam.id), TODAY)[0]["label"] == "Acme Payroll"


def test_writing_again_skips_the_suggestions_still_waiting(home):
    """proposals.supersede: a new message moves past pending suggestions in the thread (declined,
    result superseded); one that's another person's own to decide stays theirs."""
    from piglet import proposals
    setup(home)
    db = home.db
    t = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, t)
    tools.today = TODAY
    out = tools.dispatch("propose_expected_money", {"kind": "one_time", "source": "", "label": "Bonus", "amount": 500,
                                                    "starts": "2026-11-02", "ends": ""})
    db.execute("INSERT INTO proposals (id, space_id, thread_id, kind, payload_json, summary, created_at, owner_user_id) "
               "VALUES ('prop_01M5Z000000000000000000000', ?, ?, 'my_view', '{}', 'Sam view', 0, ?)",
               (home.sid, t["id"], home.sam.id))
    passed = proposals.supersede(db, t["id"], home.alex.id)
    assert [(p["id"], p["status"], p["result"]) for p in passed] == [(out["proposal_id"], "declined", "superseded")]
    assert db.execute("SELECT status FROM proposals WHERE owner_user_id = ?", (home.sam.id,)).fetchone()[0] == "pending"


def test_a_card_plan_pays_what_fits_and_says_what_doesnt(home):
    from piglet import goals
    setup(home, balance=150_000)
    db = home.db
    space = scope_for(db, Audience(home.sid))
    visa = home.account_id("visa")
    spec = goals.clean(db, space, {"goal_id": None, "kind": "pay_down", "name": "Visa payoff", "account_id": visa,
                                   "target_minor": 0, "monthly_minor": 50_000}, TODAY)
    goals.save(db, home.sid, home.alex.id, spec, TODAY)
    f = forecast.forecast(db, space, TODAY)
    [plan] = f["card_plans"]
    paid = [e for e in f["events"] if e["kind"] == "card"]
    assert all(e.get("plan") for e in paid) and sum(-e["amount_minor"] for e in paid) == plan["need_minor"] - plan["unmet_minor"]
    # It never pushes checking below zero to make the plan.
    assert min(d["balance_minor"] for d in f["days"]) >= 0 or f["short"] is None
    # A much bigger plan than checking can carry: it pays what fits, and says the rest doesn't.
    db.execute("UPDATE piggy_bank_amounts SET amount_minor = 5000000 WHERE piggy_bank_id IN "
               "(SELECT id FROM piggy_banks WHERE kind = 'pay_down')")
    f = forecast.forecast(db, space, TODAY)
    assert f["card_plans"][0]["unmet_minor"] > 0 and f["short"] is None
    assert min(d["balance_minor"] for d in f["days"]) >= 0


def test_a_card_is_paid_on_the_day_they_like(home):
    from piglet import proposals
    setup(home)
    db = home.db
    t = cv.create_thread(db, home.sid, home.alex.id, shared=True)
    tools = tools_for(home, t)
    tools.today = TODAY
    out = tools.dispatch("propose_card_payment_day", {"account_id": home.account_id("visa"), "day": 15})
    assert out["summary"] == "Pay Visa ••visa on the 15th of each month, in the forecast."
    proposals.decide(db, out["proposal_id"], home.sam.id, accept=True)
    f = forecast.forecast(db, scope_for(db, Audience(home.sid)), TODAY)
    assert [e["date"] for e in f["events"] if e["kind"] == "card"] == ["2026-10-15"]
    assert f["card_payment_days"][0]["day"] == 15
    with pytest.raises(ToolError, match="not found"):
        tools.dispatch("propose_card_payment_day", {"account_id": home.account_id("a-card"), "day": 15})


def test_each_audience_has_its_own_cap_on_expected_money(home):
    """expected.create: a person's private entries, which nobody else can see or clear, don't use
    up the space's room, and the space's don't use up theirs."""
    from piglet import expected
    db = home.db
    spec = {"kind": "one_time", "label": "Bonus", "source_key": None, "amount_minor": 100,
            "starts": "2026-11-02", "ends": None}
    alex_own = Audience(home.sid, home.alex.id)
    for _ in range(expected.MAX_ACTIVE):
        expected.create(db, alex_own, home.alex.id, spec)
    with pytest.raises(expected.ExpectedError, match="at most"):
        expected.create(db, alex_own, home.alex.id, spec)
    # The space and Sam still have room.
    for _ in range(expected.MAX_ACTIVE):
        expected.create(db, Audience(home.sid), home.sam.id, spec)
    with pytest.raises(expected.ExpectedError, match="at most"):
        expected.create(db, Audience(home.sid), home.sam.id, spec)
    expected.create(db, Audience(home.sid, home.sam.id), home.sam.id, spec)
