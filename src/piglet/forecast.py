"""Cash-flow forecast: the checking balance day by day until the next paycheck, and what's safe to
spend before then.

"After the mortgage on the 1st and the Chase payment on the 4th, you'll have about $640 until the
30th." Built only from the database, never by the model, for an audience's scope:

* **Accounts**: checking accounts in the scope that count in the budget (savings is money put
  away, not money to spend from), starting from what's available (pending included), as the bank
  shows it (the space's: its shared
  ones; a person's private conversation adds their own). The start is their latest balances.
* **Paychecks**: regular deposits detected on those accounts (``piggy_views.detect_paydays``: a
  source with a weekly, every-other-week, twice-a-month or monthly pattern), at their typical
  amount on each coming payday; one on a weekend lands the Friday before, as payroll does. Irregular money (a commission) isn't counted on: it's a bonus.
* **Bills**: recurring series on those accounts (``queries.recurring``), each on its expected
  dates at its usual amount. A card's own subscriptions arrive in its payment, not here.
* **What people told Piglet** (``expected.py``): a paycheck's new amount over a stretch, and money
  on a day (a commission, a refund, a bill), for this audience.
* **Card payments** go on the day someone likes to pay that card, when they've said
  (``card_payment_days``, by accepted proposal), else as below. A card with a payoff plan pays what the plan needs by the end of its cycle
  (what's left of the plan so far, plus the card's usual new charges until then), as it fits: what
  checking can spare on the due date while keeping a cushion (about a week of everyday spending, at
  least $500) from then on, the rest after the
  next paychecks; what doesn't fit is reported (``card_plans``), not forced into a
  negative balance. Any other card, on its next due date: what's left of its statement, but no
  more than what's usually paid on it in a month, or its minimum when there's no history.
* **Everyday spending**: what went out of those accounts in the last ``EVERYDAY_DAYS`` that wasn't
  a recurring bill or a transfer, spread evenly per day.

``safe_to_spend`` is the lowest the balance gets before the next payday (never below zero); when it
dips below zero, ``short`` says when and by how much. Every figure is an estimate and says so.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from . import expected, goals, piggy_views, queries
from .scope import Scope

HORIZON_DAYS = 45
CUSHION_DAYS = 7          # a plan's payments keep about a week of everyday spending in checking
CUSHION_MINOR = 50_000    # and at least $500
EVERYDAY_DAYS = 90
STEP = {"weekly": 7, "biweekly": 14, "monthly": None, "yearly": None}
CARD_PAYMENT_DETAILED = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
# Money that's put away rather than spent from: not "safe to spend".
NOT_SPENDING = ("savings", "money market", "cd", "hsa", "cash management")


def _accounts(db: sqlite3.Connection, scope: Scope) -> list[sqlite3.Row]:
    where, params = scope.sql("id")
    return db.execute(f"SELECT id, name, mask, type, currency FROM accounts WHERE {where} AND include_in_budget = 1 "
                      "AND type = 'depository' AND coalesce(subtype, '') NOT IN (SELECT value FROM json_each(?)) "
                      "AND hidden = 0 AND closed_at IS NULL ORDER BY name", [*params, json.dumps(NOT_SPENDING)]).fetchall()


def _cards(db: sqlite3.Connection, scope: Scope) -> list[sqlite3.Row]:
    where, params = scope.sql("id")
    return db.execute(f"SELECT id, name, mask FROM accounts WHERE {where} AND type = 'credit' AND hidden = 0 "
                      "AND closed_at IS NULL ORDER BY name", params).fetchall()


def _on_day(day: int, today: date, k: int) -> date:
    """The ``k``-th date after today that falls on ``day`` of its month (the last day when shorter)."""
    first = today.replace(day=1)
    out, n = [], 0
    while len(out) <= k:
        m = goals._months_after(first, n)
        d = m.replace(day=min(day, piggy_views._month_end(m).day))
        if d > today:
            out.append(d)
        n += 1
    return out[k]


def _plan_needs(db: sqlite3.Connection, scope: Scope, today: date) -> dict[str, dict[str, Any]]:
    """Card -> what its payoff plan needs paid by the end of its cycle: what's left of the plan so
    far, plus the card's usual new charges until then (they're paid from checking too)."""
    out: dict[str, dict[str, Any]] = {}
    for g in goals.rows(db, scope, today.strftime("%Y-%m")):
        if g["kind"] != "pay_down" or g["account_type"] != "credit":
            continue
        e = goals.evaluate(db, g, today, order=False)
        t = e["plan"]["to_date"] if e["plan"] else None
        if e["reached"] or t is None:
            continue
        by = date.fromisoformat(t["by"])
        charges = round(Fraction(e["plan"]["typical_charges_minor"] or 0) * max(0, (by - today).days) / goals.DAYS_PER_MONTH)
        card = (e["plan"]["focus"] or {}).get("account_id") or g["account_id"]
        out[card] = {"goal": g["name"], "by": t["by"],
                     "need_minor": max(0, t["expected_minor"] - t["down_minor"]) + charges}
    return out


def _repeat(first: date, cadence: str, until: date) -> list[date]:
    """``first`` and the dates after it on its cadence, through ``until``."""
    out, d, k = [], first, 0
    while d <= until and k < 400:
        out.append(d)
        k += 1
        step = STEP.get(cadence)
        if step:
            d = first + timedelta(days=step * k)
        elif cadence == "monthly":
            d = goals._months_after(first, k)
        elif cadence == "yearly":
            d = goals._months_after(first, 12 * k)
        else:
            break
    return out


def _label(name: str, mask: str | None) -> str:
    return name + (f" ••{mask}" if mask else "")


def forecast(db: sqlite3.Connection, scope: Scope, today: date) -> dict[str, Any] | None:
    """The forecast for this scope from ``today``, or None without a checking or savings account."""
    accts = _accounts(db, scope)
    if not accts:
        return None
    ids = [a["id"] for a in accts]
    # What's available (pending deposits and charges included), as the bank shows it, else posted.
    bals = [db.execute("SELECT coalesce(available_minor, current_minor), as_of_date FROM balance_snapshots "
                       "WHERE account_id = ? AND current_minor IS NOT NULL ORDER BY as_of_date DESC LIMIT 1",
                       (a,)).fetchone() for a in ids]
    if any(b is None for b in bals):
        return None
    start = sum(b[0] for b in bals)  # type: ignore[index]
    as_of = min(b[1] for b in bals)  # type: ignore[index]
    sub = Scope(scope.audience, frozenset(ids))  # just these accounts
    until = today + timedelta(days=HORIZON_DAYS)
    events: list[dict[str, Any]] = []

    # Paychecks, at what people told Piglet they'll be (expected.py) where they did.
    told = expected.active(db, scope.audience, today)
    pays = piggy_views.detect_paydays(db, sub, today)
    for p in pays:
        sched = piggy_views.PaySchedule(p["suggested_schedule"]["cadence"],
                                        date.fromisoformat(p["suggested_schedule"]["anchor"]),
                                        p["suggested_schedule"]["second_day"])
        d = today - timedelta(days=3)  # a weekend payday from just before today comes early, today or before
        for _ in range(60):
            _, d = piggy_views.paydays(sched, d)
            if d > until + timedelta(days=2):
                break
            # A payday on a weekend lands the Friday before, as payroll does.
            lands = d - timedelta(days=max(0, d.weekday() - 4))
            if today < lands <= until:
                change = next((x for x in told if x["kind"] == "paycheck" and x["source_key"] == p["key"]
                               and x["starts"] <= d.isoformat() <= (x["ends"] or "9999")), None)
                events.append({"date": lands.isoformat(), "kind": "income", "label": p["source"],
                               "amount_minor": change["amount_minor"] if change else p["typical_amount_minor"],
                               **({"expected": True} if change else {})})

    # Money on a day that someone told Piglet about: a commission, a refund, a big bill.
    for x in told:
        if x["kind"] == "one_time" and today.isoformat() <= x["starts"] <= until.isoformat():
            events.append({"date": x["starts"], "kind": "expected", "label": x["label"],
                           "amount_minor": x["amount_minor"], "expected": True})

    # Bills on these accounts.
    for r in queries.recurring(db, sub):
        if not r["next_expected_date"] or r["cadence"] == "irregular" or r["paid_back"]:
            continue
        first = date.fromisoformat(r["next_expected_date"])
        if first < today:  # due and not seen yet: expect it now
            first = today
        amount = r["expected_amount_minor"] or r["last_amount_minor"] or 0
        for d in _repeat(first, r["cadence"], until):
            events.append({"date": d.isoformat(), "kind": "bill", "label": r["merchant_name"], "amount_minor": -amount})

    # Card payments. A card with a payoff plan pays what the plan needs (placed below, as it fits);
    # any other pays what's left of its statement, but no more than what's usually paid on it.
    plans = _plan_needs(db, scope, today)
    deferred: list[tuple[sqlite3.Row, list[str], dict[str, Any]]] = []
    pay_days = {r[0]: r[1] for r in db.execute("SELECT account_id, pay_day FROM card_payment_days WHERE space_id = ?",
                                               (scope.space_id,))}
    for c in _cards(db, scope):
        # The day they like to pay this card, if they said ("I pay my cards on the 15th").
        liked = pay_days.get(c["id"])
        liked_dates = [_on_day(liked, today, k).isoformat() for k in range(3)] if liked else []
        lia = db.execute("SELECT minimum_payment_minor, next_payment_due_date FROM liabilities WHERE account_id = ?",
                         (c["id"],)).fetchone()
        cc = goals.carried(db, c["id"], "credit", today)
        i = cc.latest(today) if cc is not None else None
        due = (lia["next_payment_due_date"] if lia and lia["next_payment_due_date"] else None) \
            or (cc.statements[i].due.isoformat() if cc is not None and i is not None else None)
        if c["id"] in plans:
            deferred.append((c, liked_dates or [max(due or "", (today + timedelta(days=1)).isoformat())], plans[c["id"]]))
            continue
        if liked_dates:
            due = liked_dates[0]
        if not due or due < today.isoformat():
            continue
        left = cc.on(today) if cc is not None else None
        paid, _, _ = goals.card_window(db, c["id"], today - timedelta(days=EVERYDAY_DAYS - 1), today)
        usual = round(Fraction(paid) * goals.DAYS_PER_MONTH / EVERYDAY_DAYS) if paid else 0
        amount = (min(left, usual) if usual else left) if left is not None else 0
        if not amount:
            amount = (lia["minimum_payment_minor"] if lia else 0) or 0
        if amount > 0 and due <= until.isoformat():
            events.append({"date": due, "kind": "card", "label": f"{_label(c['name'], c['mask'])} payment",
                           "amount_minor": -amount})

    # Everyday spending: what wasn't a recurring bill or a transfer, per day.
    first_day = today - timedelta(days=EVERYDAY_DAYS)
    where, params = sub.sql("t.account_id")
    row = db.execute(
        f"""SELECT -coalesce(sum(t.amount_minor), 0) FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND {queries._SPENDING_WHERE} AND t.amount_minor < 0 AND t.recurring_series_id IS NULL
              AND coalesce(t.provider_category_detailed, '') != ? AND t.date > ? AND t.date <= ?""",
        [*params, CARD_PAYMENT_DETAILED, first_day.isoformat(), today.isoformat()]).fetchone()
    daily = round(Fraction(row[0], EVERYDAY_DAYS)) if row[0] > 0 else 0

    # Day by day.
    def run(evts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_day: dict[str, int] = {}
        for e in evts:
            by_day[e["date"]] = by_day.get(e["date"], 0) + e["amount_minor"]
        bal, out = start, []
        for k in range(HORIZON_DAYS + 1):
            d = (today + timedelta(days=k)).isoformat()
            if k:
                bal -= daily
            bal += by_day.get(d, 0)
            out.append({"date": d, "balance_minor": bal})
        return out

    paydays = sorted({e["date"] for e in events if e["kind"] == "income" and e["date"] > today.isoformat()})
    # A plan's payment goes in as it fits: what checking can spare on the first day (keeping it
    # above zero from then on), the rest after the next paychecks. What doesn't fit by
    # the end of the horizon is said, not forced into a negative balance.
    card_plans = []
    cushion = max(CUSHION_MINOR, CUSHION_DAYS * daily)  # never planned down to the last dollar
    for c, dates, need in deferred:
        left = need["need_minor"]
        # On the days they like to pay it; else the due date, then the next paydays.
        for d in (dates if len(dates) > 1 else [dates[0], *[p for p in paydays if p > dates[0]][:2]]):
            if left <= 0 or d > until.isoformat():
                break
            # A payment lowers every balance after it, so it fits only what the lowest of them can spare.
            window = [x["balance_minor"] for x in run(events) if x["date"] >= d]
            fits = max(0, min(window) - cushion) // 1000 * 1000 if window else 0  # whole $10s, a cushion kept
            amount = min(left, fits)
            if amount > 0:
                events.append({"date": d, "kind": "card", "label": f"{_label(c['name'], c['mask'])} payment",
                               "amount_minor": -amount, "plan": True})
                left -= amount
        card_plans.append({"card": _label(c["name"], c["mask"]), "goal": need["goal"], "need_minor": need["need_minor"],
                           "by": need["by"], "unmet_minor": max(0, left)})
    events.sort(key=lambda e: (e["date"], e["amount_minor"]))
    next_payday = paydays[0] if paydays else None
    days = run(events)
    stop = next_payday or (today + timedelta(days=30)).isoformat()
    window = [x for x in days if x["date"] < stop] or days[:1]
    low = min(window, key=lambda x: x["balance_minor"])
    return {"currency": accts[0]["currency"], "accounts": [_label(a["name"], a["mask"]) for a in accts],
            # what it's built from (an alert about it goes when any of these is disconnected: purge.py)
            "account_ids": ids + [c["id"] for c in _cards(db, scope)],
            "start_minor": start, "as_of": as_of, "next_payday": next_payday,
            "safe_to_spend_minor": max(0, low["balance_minor"]),
            "lowest": {"date": low["date"], "balance_minor": low["balance_minor"]},
            "short": ({"date": low["date"], "minor": -low["balance_minor"]} if low["balance_minor"] < 0 else None),
            "everyday_per_day_minor": daily, "horizon_days": HORIZON_DAYS, "card_plans": card_plans,
            "card_payment_days": [{"card": _label(c["name"], c["mask"]), "account_id": c["id"], "day": pay_days[c["id"]]}
                                  for c in _cards(db, scope) if c["id"] in pay_days],
            "paychecks": [{"source": p["source"], "key": p["key"], "usual_amount_minor": p["typical_amount_minor"],
                           "described": p["described"]} for p in pays],
            "told": [{"id": x["id"], "kind": x["kind"], "label": x["label"], "amount_minor": x["amount_minor"],
                      "starts": x["starts"], "ends": x["ends"]} for x in told],
            "events": [e for e in events if e["date"] >= today.isoformat()], "days": days, "estimate": True}
