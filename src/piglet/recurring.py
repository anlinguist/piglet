"""Recurring charges (subscriptions and bills), detected from each account's own history.

Detection runs inside every sync's transaction (``refresh``), over the synced connection's
accounts, and rewrites that account's series from its last ~2 years of posted money out:

* **Grouping.** Charges are grouped by merchant (Plaid's ``merchant_name``, else the
  description with digits and noise words removed). A merchant with several subscriptions
  at different prices (two app-store charges) is split into groups of near-identical
  amounts when the whole group isn't regular, but not for everyday spending (dining,
  groceries, transportation, personal care, travel), and never into a yearly series: two
  $12 burritos a year apart aren't a subscription.
* **Cadence.** The gaps between charges must fit weekly, every two weeks, monthly or
  yearly, allowing a missed charge (a gap of two periods). Only the most recent regular
  run counts, so one-off purchases at the same merchant before a subscription started
  don't hide it.
* **Amounts.** Subscriptions are *fixed*: earlier charges within 10% (or $2) of each
  other, and the latest within 50% of them (so a price increase is still the same series).
  Bills (utilities, loans, insurance, services, health) may be *variable*. Groceries,
  dining and shopping qualify only when fixed, which keeps weekly grocery runs out.
* **Paid early.** A monthly bill paid up to EARLY_DAYS before the month it's for (its due date
  is on a weekend, or autopay runs ahead), in a month whose payment was already made, counts
  toward the next month (``transactions.budget_date``, the first of it), pending or posted, so
  the piggy banks don't count two mortgages in one month and none in the next.
* **Never**: card interest and bank fees, restaurants and groceries (a regular coffee isn't a
  subscription), and personal-care appointments (salon, massage), however regular; a gym
  membership still counts.

Visibility: a series belongs to one account, and every read filters on the account
scope, so a private card's subscriptions stay private. ``cancelled_by_user`` series are
never revived. People's choices (``set_choice``: cancelled, not recurring, paid back by work)
are kept through every refresh. A series whose pattern stops is marked ``stale``.
"""

from __future__ import annotations

import re
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import date, timedelta

from .db import now
from .ids import new_id

LOOKBACK_DAYS = 760
EARLY_DAYS = 6  # a monthly bill paid this many days before the next month can be that month's
MAX_RUN = 12  # judge regularity on at most the last 12 charges


@dataclass(frozen=True)
class Cadence:
    name: str
    days: float
    low: int
    high: int
    min_count: int
    grace: int  # days past the expected date before a series is stale


CADENCES = (
    Cadence("weekly", 7, 5, 9, 4, 4),
    Cadence("biweekly", 14, 12, 16, 4, 6),
    Cadence("monthly", 30.44, 26, 35, 3, 10),
    Cadence("yearly", 365.25, 350, 380, 2, 30),
)
BY_NAME = {c.name: c for c in CADENCES}
VARIABLE_OK = frozenset({"rent_utilities", "loan_payments", "services", "health", "home", "taxes_giving"})
# Places people buy from again and again at similar prices, where a repeat isn't a subscription.
EVERYDAY = frozenset({"dining", "groceries", "transportation", "personal_care", "travel"})
# Never recurring charges, however regular: card interest and bank fees, and appointments (a
# haircut or massage every month). A gym membership is the exception in personal care.
NEVER = ("BANK_FEES",)
APPOINTMENTS_EXCEPT = "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"


def _never(category_key: str | None, detailed: str | None) -> bool:
    if category_key in ("fees", "dining", "groceries") or (detailed or "").startswith(NEVER):
        return True  # interest and fees; a coffee or burger habit, the weekly shop
    return category_key == "personal_care" and detailed != APPOINTMENTS_EXCEPT
PER_MONTH = {"weekly": 52 / 12, "biweekly": 26 / 12, "monthly": 1, "yearly": 1 / 12}

_NOISE = frozenset("""pos ach debit credit purchase recurring payment pmt card visa mc mastercard online web
www com inc llc co ltd the autopay auto pay bill billing ppd id ref web sq tst""".split())


def merchant_key(merchant: str | None, description: str) -> tuple[str, str]:
    """(match key, display name) for a charge."""
    if merchant and merchant.strip():
        return " ".join(merchant.casefold().split()), merchant.strip()
    words = [w for w in re.sub(r"[^a-z& ]+", " ", description.casefold()).split()
             if w not in _NOISE and len(w) > 1]
    key = " ".join(words[:3]) or description.casefold().strip()[:40]
    return key, key.title()


@dataclass
class Charge:
    id: str
    date: date
    amount: int  # positive: money out
    currency: str
    category_id: str | None
    category_key: str | None


@dataclass
class Candidate:
    key: str
    name: str
    cadence: Cadence
    kind: str
    run: list[Charge]
    expected: int
    first_txn_id: str
    status: str
    next_expected: date
    previous: int | None = None


def add_period(d: date, cadence: Cadence) -> date:
    if cadence.name == "monthly":
        y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        for day in (d.day, 30, 29, 28):
            try:
                return date(y, m, day)
            except ValueError:
                continue
    if cadence.name == "yearly":
        try:
            return d.replace(year=d.year + 1)
        except ValueError:  # Feb 29
            return d.replace(year=d.year + 1, day=28)
    return d + timedelta(days=round(cadence.days))


def _regular(run: list[Charge]) -> Cadence | None:
    gaps = [(b.date - a.date).days for a, b in zip(run, run[1:])]
    if not gaps:
        return None
    med = statistics.median(gaps)
    for c in CADENCES:
        if c.low <= med <= c.high and len(run) >= c.min_count:
            on = sum(c.low <= g <= c.high for g in gaps)
            missed = sum(2 * c.low <= g <= 2 * c.high for g in gaps) if c.name != "yearly" else 0
            if on + missed == len(gaps) and on * 3 >= len(gaps) * 2:
                return c
    return None


def _amount_kind(run: list[Charge]) -> tuple[str, int] | None:
    """('fixed' | 'variable', expected amount) or None."""
    amounts = [c.amount for c in run]
    prior = amounts[:-1][-5:] or amounts
    base = statistics.median(prior)
    if base <= 0:
        return None
    if all(abs(a - base) <= max(base * 0.10, 200) for a in prior) and abs(amounts[-1] - base) <= base * 0.5:
        return "fixed", int(base)
    if run[-1].category_key in VARIABLE_OK and all(base / 3 <= a <= base * 3 for a in amounts):
        return "variable", int(statistics.median(amounts[-3:]))
    return None


def _analyze(key: str, name: str, charges: list[Charge], today: date) -> Candidate | None:
    if len({c.currency for c in charges}) != 1:
        return None
    run = charges[-MAX_RUN:]
    while len(run) >= 2:  # the most recent regular run
        cadence = _regular(run)
        kind = _amount_kind(run) if cadence else None
        if cadence and kind:
            nxt = add_period(run[-1].date, cadence)
            status = "stale" if today > nxt + timedelta(days=cadence.grace) else "active"
            return Candidate(key, name, cadence, kind[0], run, kind[1],
                             first_txn_id=run[cadence.min_count - 1].id, status=status, next_expected=nxt,
                             previous=run[-2].amount)
        run = run[1:]
    return None


def _clusters(charges: list[Charge]) -> list[list[Charge]]:
    """Split one merchant's charges into groups of near-identical amounts (within 2% or 50¢):
    subscriptions charge the same price each time."""
    groups: list[list[Charge]] = []
    for c in sorted(charges, key=lambda c: c.amount):
        if groups and c.amount <= groups[-1][0].amount * 1.02 + 50:
            groups[-1].append(c)
        else:
            groups.append([c])
    return [sorted(g, key=lambda c: (c.date, c.id)) for g in groups if len(g) >= 2]


def detect(db: sqlite3.Connection, account_id: str, today: date) -> list[Candidate]:
    rows = db.execute(
        """SELECT t.id, t.date, t.amount_minor, t.currency, t.merchant_name, t.raw_description,
                  t.category_id, c.key AS category_key, t.provider_category_detailed AS detailed
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.account_id = ? AND t.removed_at IS NULL AND t.pending = 0 AND t.amount_minor < 0
             AND t.is_transfer = 0 AND (c.grp IS NULL OR c.grp NOT IN ('transfer', 'income'))
             AND t.date >= ?
           ORDER BY t.date, t.id""",
        (account_id, (today - timedelta(days=LOOKBACK_DAYS)).isoformat())).fetchall()
    groups: dict[str, tuple[str, list[Charge]]] = {}
    for r in rows:
        if _never(r["category_key"], r["detailed"]):
            continue
        key, name = merchant_key(r["merchant_name"], r["raw_description"])
        groups.setdefault(key, (name, []))[1].append(Charge(
            r["id"], date.fromisoformat(r["date"]), -r["amount_minor"], r["currency"],
            r["category_id"], r["category_key"]))
    out = []
    for key, (name, charges) in groups.items():
        if len(charges) < 2:
            continue
        whole = _analyze(key, name, charges, today)
        if whole:
            out.append(whole)
            continue
        if charges[-1].category_key in EVERYDAY:
            continue  # a regular habit at a restaurant or gas station isn't a subscription
        for cluster in _clusters(charges):
            c = _analyze(f"{key}|{statistics.median(x.amount for x in cluster):.0f}", name, cluster, today)
            if c and c.cadence.name != "yearly":  # a yearly series hiding among other purchases is chance
                out.append(c)
    return out


def refresh(db: sqlite3.Connection, account_ids: list[str], today: date) -> None:
    """Rewrite these accounts' detected series and link their charges. Call inside the
    sync's transaction."""
    t = now()
    for account_id in account_ids:
        acct = db.execute("SELECT space_id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if acct is None:
            continue
        existing = {r["match_key"]: r for r in db.execute(
            "SELECT * FROM recurring_series WHERE account_id = ?", (account_id,))}
        found = detect(db, account_id, today)
        db.execute("UPDATE transactions SET recurring_series_id = NULL "
                   "WHERE account_id = ? AND recurring_series_id IS NOT NULL", (account_id,))
        for c in found:
            last = c.run[-1]
            fields = dict(merchant_name=c.name, category_id=last.category_id, cadence=c.cadence.name,
                          amount_kind=c.kind, currency=last.currency, expected_amount_minor=c.expected,
                          last_amount_minor=last.amount, previous_amount_minor=c.previous,
                          last_date=last.date.isoformat(), last_txn_id=last.id,
                          next_expected_date=c.next_expected.isoformat(), updated_at=t)
            row = existing.pop(c.key, None)
            if row is None:
                sid = new_id("rec")
                cols = {"id": sid, "space_id": acct["space_id"], "account_id": account_id, "match_key": c.key,
                        "status": c.status, "detected_by": "piglet", "first_txn_id": c.first_txn_id,
                        "created_at": t, **fields}
                db.execute(f"INSERT INTO recurring_series ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           list(cols.values()))
            else:
                sid = row["id"]
                if row["status"] != "cancelled_by_user":
                    fields["status"] = c.status
                db.execute(f"UPDATE recurring_series SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                           [*fields.values(), sid])
            db.executemany("UPDATE transactions SET recurring_series_id = ? WHERE id = ?",
                           [(sid, ch.id) for ch in c.run])
            if row is not None and row["paid_back_at"]:  # paid back by work: new charges stay out of piggy banks
                db.execute("UPDATE transactions SET budget_excluded = 1 WHERE recurring_series_id = ? "
                           "AND created_at >= ?", (sid, row["paid_back_at"]))
        _paid_early(db, account_id, found)
        for row in existing.values():
            if row["status"] != "active" or row["not_recurring"] or row["paid_back_at"]:
                continue  # people's choices about a series are kept, whatever the pattern does
            cad = BY_NAME.get(row["cadence"])
            due = date.fromisoformat(row["next_expected_date"]) + timedelta(days=cad.grace if cad else 30)
            if today > due:  # the charges stopped: probably cancelled
                db.execute("UPDATE recurring_series SET status = 'stale', updated_at = ? WHERE id = ?",
                           (t, row["id"]))
            elif row["detected_by"] == "piglet":  # not overdue, yet no longer a pattern: it never was one
                db.execute("DELETE FROM recurring_series WHERE id = ?", (row["id"],))


def _next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _paid_early(db: sqlite3.Connection, account_id: str, found: list[Candidate]) -> None:
    """Set budget_date on this account's monthly bills paid early (see the module docstring),
    including a pending one: it isn't in the series yet but has its merchant and amount."""
    db.execute("UPDATE transactions SET budget_date = NULL WHERE account_id = ? AND budget_date IS NOT NULL",
               (account_id,))
    monthly = [c for c in found if c.cadence.name == "monthly" and c.status == "active"]
    if not monthly:
        return
    pending = db.execute(
        "SELECT id, date, amount_minor, merchant_name, raw_description FROM transactions t "
        "WHERE account_id = ? AND removed_at IS NULL AND pending = 1 AND amount_minor < 0 "
        "AND NOT EXISTS (SELECT 1 FROM transactions p WHERE p.account_id = t.account_id "
        "AND p.pending_provider_txn_id = t.provider_txn_id AND p.removed_at IS NULL)",  # posted since
        (account_id,)).fetchall()
    for c in monthly:
        base = c.key.split("|")[0]
        charges = [(ch.date, ch.id) for ch in c.run]
        charges += [(date.fromisoformat(r["date"]), r["id"]) for r in pending
                    if merchant_key(r["merchant_name"], r["raw_description"])[0] == base
                    and abs(-r["amount_minor"] - c.expected) <= max(c.expected * 0.10, 200)]
        paid: set[date] = set()  # months with a payment counted (their first days)
        early = []
        for d, txn_id in sorted(charges):
            month, nxt = d.replace(day=1), _next_month(d)
            if month in paid and (nxt - d).days <= EARLY_DAYS and nxt not in paid:
                paid.add(nxt)
                early.append((nxt.isoformat(), txn_id))
            else:
                paid.add(month)
        db.executemany("UPDATE transactions SET budget_date = ? WHERE id = ?", early)


def monthly_minor(cadence: str, amount: int) -> int:
    return round(amount * PER_MONTH.get(cadence, 0))


CHOICES = ("cancelled", "not_recurring", "paid_back", "not_paid_back", "undo")


def set_choice(db: sqlite3.Connection, series_id: str, choice: str) -> None:
    """Record what someone said about a series (the caller has checked it's in their view).
    paid_back leaves its charges out of piggy banks (from now on, and the ones already here)."""
    if choice not in CHOICES:
        raise ValueError("choice must be cancelled, not_recurring, paid_back, not_paid_back or undo")
    t = now()
    if choice == "cancelled":
        db.execute("UPDATE recurring_series SET status = 'cancelled_by_user', cancelled_at = ?, updated_at = ? "
                   "WHERE id = ?", (t, t, series_id))
    elif choice == "not_recurring":
        db.execute("UPDATE recurring_series SET not_recurring = 1, updated_at = ? WHERE id = ?", (t, series_id))
    elif choice == "paid_back":
        db.execute("UPDATE recurring_series SET paid_back_at = ?, updated_at = ? WHERE id = ?", (t, t, series_id))
        db.execute("UPDATE transactions SET budget_excluded = 1 WHERE recurring_series_id = ?", (series_id,))
    elif choice == "not_paid_back":
        db.execute("UPDATE recurring_series SET paid_back_at = NULL, updated_at = ? WHERE id = ?", (t, series_id))
        db.execute("UPDATE transactions SET budget_excluded = 0 WHERE recurring_series_id = ?", (series_id,))
    else:  # undo a cancel or a "not recurring"
        db.execute("UPDATE recurring_series SET status = 'active', cancelled_at = NULL, not_recurring = 0, "
                   "updated_at = ? WHERE id = ?", (t, series_id))
