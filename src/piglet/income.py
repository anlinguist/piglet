"""Income against the plan: what comes in each month next to what the piggy banks and goals ask for.

"$13,940 in · $12,250 in piggy banks · $4,000 to goals · $2,310 over." It's the space's: income is
money in on the shared accounts counted in the budget (the same accounts the piggy banks count),
in income categories and not a transfer between the space's own accounts, so every member sees
the same numbers and a private paycheck never shows.

* **Income** is a usual month's: the average of the ``USUAL_MONTHS`` full months before this one
  (a paycheck that lands twice a month, or a commission now and then, averages out), and this
  month so far beside it. Without that much history it's this month so far, and says so.
* **Piggy banks** are this month's monthly amounts, the spending plan (what's spent and left is
  on the piggy banks themselves).
* **Outside the piggy banks**: a usual month of spending on those accounts that no piggy bank
  counts (bills people leave out of the budget, like a mortgage). Without it "left" would count
  money that's already spoken for.
* **Goals** are what the space's goals ask for a month: a payoff plan's monthly amount (on top of
  what goes on the card, which is already in the piggy banks), a goal with a date what reaching
  it takes a month. A goal waiting its turn in the funding order asks for nothing, and a person's
  own private goals aren't the space's, so they don't count here.
* **Left** = income − piggy banks − outside spending − goals: negative is over.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from . import goals, piggy_banks, queries
from .piggy_banks import add_months
from .scope import Audience, scope_for

USUAL_MONTHS = 3
HISTORY_SLACK_DAYS = 20  # history from within this many days of a month's start counts as the month


def _income(db: sqlite3.Connection, space_id: str, first: str, last: str) -> dict[str, int]:
    """Income per month ('YYYY-MM') from ``first`` through ``last`` on the space's budget accounts."""
    start, _ = queries._month_bounds(first)
    _, end = queries._month_bounds(last)
    rows = db.execute(
        """SELECT substr(t.date, 1, 7) AS month, sum(t.amount_minor) AS minor
           FROM transactions t JOIN categories c ON c.id = t.category_id
           JOIN accounts a ON a.id = t.account_id
           WHERE a.space_id = ? AND a.visibility = 'shared' AND a.include_in_budget = 1 AND a.hidden = 0
             AND t.removed_at IS NULL AND t.is_transfer = 0 AND c.grp = 'income' AND t.amount_minor > 0
             AND t.date BETWEEN ? AND ?
           GROUP BY month""", (space_id, start, end)).fetchall()
    return {r["month"]: r["minor"] for r in rows}


def _has_history(db: sqlite3.Connection, space_id: str, before: str) -> bool:
    """Whether the budget accounts have transactions from before ``before`` (a 'YYYY-MM-DD')."""
    return db.execute(
        "SELECT 1 FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE a.space_id = ? "
        "AND a.visibility = 'shared' AND a.include_in_budget = 1 AND t.removed_at IS NULL AND t.date < ? LIMIT 1",
        (space_id, before)).fetchone() is not None


def month_plan(db: sqlite3.Connection, space_id: str, month: str, today: date) -> dict[str, Any] | None:
    """Income, piggy banks, goals and what's left for ``month`` (None when there are no piggy
    banks yet). Built for the space's audience only."""
    scope = scope_for(db, Audience(space_id))
    st = piggy_banks.status(db, scope, month)
    if not st["piggy_banks"]:
        return None
    first = add_months(month, -USUAL_MONTHS)
    by_month = _income(db, space_id, first, month)
    # The accounts reach back to (about) the start of the first of those months.
    full = _has_history(db, space_id, (date.fromisoformat(queries._month_bounds(first)[0]) + timedelta(days=HISTORY_SLACK_DAYS)).isoformat())
    usual = (round(sum(by_month.get(add_months(month, -i), 0) for i in range(1, USUAL_MONTHS + 1)) / USUAL_MONTHS)
             if full else by_month.get(month, 0))
    budgeted = sum(r["monthly_minor"] for r in st["piggy_banks"])
    asks = []
    if month == today.strftime("%Y-%m"):  # goals are about now
        for g in goals.rows(db, scope, month):
            if g["audience_user_id"] is not None:
                continue
            e = goals.evaluate(db, g, today)
            if e["reached"] or e["waiting_for"]:
                continue
            ask = (e["plan"]["amount_minor"] if e["plan"] else
                   (e["needed"] or {}).get("per_month_minor", 0) or (g["monthly_minor"] or 0))
            if ask:
                asks.append({"id": g["id"], "name": g["name"], "monthly_minor": ask})
    goal_total = sum(a["monthly_minor"] for a in asks)
    outside = piggy_banks.by_account(db, scope, month)["not_in_a_piggy_bank"]
    outside_minor = sum(x["usual_month_minor"] if full else x["this_month_minor"] for x in outside)
    return {"currency": st["currency"], "usual_income_minor": usual, "income_is_usual": full,
            "income_this_month_minor": by_month.get(month, 0), "usual_months": USUAL_MONTHS,
            "piggy_banks_minor": budgeted, "outside_minor": outside_minor, "goals_minor": goal_total, "goals": asks,
            "left_minor": usual - budgeted - outside_minor - goal_total,
            # the space's first budget month (it began partway through: it won't line up yet)
            "first_month": piggy_banks.first_month(db, space_id) == month}
