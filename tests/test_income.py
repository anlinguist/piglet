"""Income against the plan (income.py): a usual month's income on the space's budget accounts next
to the piggy banks and the space's goals. Private income never counts."""

from __future__ import annotations

from datetime import date

from piglet import income
from piglet.categories import ids_by_key
from piglet.providers.base import SyncBatch
from piglet.spaces import set_account_visibility

from .conftest import TODAY, acct, make_piggy_bank, txn


def pay(account: str, day: str, amount: int = 600_000):
    return txn(account, amount, merchant="Acme Payroll", primary="INCOME", detailed="INCOME_WAGES", date=day)


def test_income_against_piggy_banks_and_goals(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    assert income.month_plan(db, home.sid, "2026-10", TODAY) is None  # no piggy banks yet
    make_piggy_bank(db, home.sid, home.alex.id, "Food", 900_000, category_ids=[cats["groceries"]])
    conn = db.execute("SELECT c.id FROM connections c JOIN accounts a ON a.connection_id = c.id "
                      "WHERE a.provider_account_id = 'joint'").fetchone()[0]
    tok = next(t for t, it in home.provider.items.items() if it.institution_name == "Big Bank")
    # Twice a month on the joint account for three months, and a bonus once; a private paycheck too.
    home.sync(conn, tok, SyncBatch(accounts=[acct("joint"), acct("a-card", type="credit")], added=[
        *[pay("joint", f"2026-{m:02d}-{d:02d}") for m in (7, 8, 9) for d in (15, 30)],
        pay("joint", "2026-09-30", 300_000), pay("joint", "2026-10-09"),
        # A mortgage no piggy bank counts: spoken for all the same.
        *[txn("joint", -250_000, merchant="Home Loans", primary="LOAN_PAYMENTS", detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT",
              date=f"2026-{m:02d}-01") for m in (7, 8, 9)],
        txn("joint", 50_000, merchant="Savings", primary="TRANSFER_IN", detailed="TRANSFER_IN_ACCOUNT_TRANSFER",
            date="2026-09-20")]))
    s_conn = db.execute("SELECT c.id FROM connections c JOIN accounts a ON a.connection_id = c.id "
                        "WHERE a.provider_account_id = 's-card'").fetchone()[0]
    s_tok = next(t for t, it in home.provider.items.items() if it.institution_name == "Card Co")
    home.sync(s_conn, s_tok, SyncBatch(accounts=[acct("s-card", type="credit"), acct("s-check")],
                                       added=[pay("s-check", "2026-09-15", 999_900)]))
    set_account_visibility(db, home.account_id("s-check"), home.sam.id, "private")
    p = income.month_plan(db, home.sid, "2026-10", TODAY)
    # (3 × $12,000 + $3,000) / 3; the transfer and the private paycheck don't count.
    assert (p["usual_income_minor"], p["income_is_usual"], p["income_this_month_minor"]) == (1_300_000, True, 600_000)
    assert (p["piggy_banks_minor"], p["outside_minor"], p["goals_minor"], p["left_minor"]) == (900_000, 250_000, 0, 150_000)
    # A space goal with a date asks for what reaching it takes each month.
    from piglet import goals
    from piglet.scope import Audience, scope_for
    space = scope_for(db, Audience(home.sid))
    goals.save(db, home.sid, home.alex.id, goals.clean(db, space, {
        "goal_id": None, "kind": "save", "name": "Trip", "pool": "joint", "target_minor": 120_000,
        "target_date": "2027-10-12"}, TODAY), TODAY)
    p = income.month_plan(db, home.sid, "2026-10", TODAY)
    assert [g["name"] for g in p["goals"]] == ["Trip"] and 9_000 < p["goals_minor"] < 11_000
    assert p["left_minor"] == 1_300_000 - 900_000 - 250_000 - p["goals_minor"]

def test_without_history_it_uses_this_month(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Food", 100_000, category_ids=[cats["groceries"]])
    p = income.month_plan(db, home.sid, "2026-10", date(2026, 10, 12))
    assert (p["income_is_usual"], p["usual_income_minor"], p["left_minor"]) == (False, 0, -100_000)
