"""Piggy banks: a space's monthly budget.

* **A piggy bank** has a monthly amount, the categories that feed it and a leftover rule for
  money not spent by the end of a month:
  ``reset``, ``rollover`` (it adds to next month) or ``put_toward`` (``leftover_to`` says
  where, like "Credit card debt"; Piglet can't move money, so the recap says how much). Put toward
  one of the space's pool goals (``leftover_goal_id``, goals.py), the leftover is set aside for that
  goal at the month's end, as far as the pool has free money (proactive.goal_leftovers).
* **Spending** counts only space-shared accounts with ``include_in_budget``, so every member
  sees the same numbers in every view (``tests/test_visibility.py``). Refunds put money back
  (in a shared category, into the piggy bank the purchase they refund was sorted into).
  A purchase can be left out of piggy banks (``set_excluded``: a reimbursed work expense).
* **Shared categories**: a category can feed several piggy banks (Shopping might be the
  family's or one person's). A purchase in one counts toward the piggy bank someone sorts it
  into (``sort``; ``transactions.piggy_bank_id``, sticky) and toward none until then
  (``to_sort``); proactive.py asks the space about each one. Any purchase can be sorted into
  any piggy bank this way, whatever its category feeds; that choice wins while it exists.
* **Order**: ``position``; the first few show on the home screen without scrolling.
* **Goals** (``save``, ``pay_down``: goals.py) are rows here too, measured from an account's
  balance. Everything in this module is about spending, so it reads only ``kind = 'spend'``:
  goals are never in a month's status, sorting, moves, leftovers or the recap.
* **Going over** shows red; nothing is taken from next month. A **move** shifts money
  between two piggy banks for one month only ("$60 from Fun to Groceries").
* **History**: amounts, leftover rules and categories are versioned together by
  ``effective_from`` (``piggy_bank_amounts``) and a removed piggy bank keeps its months, so a
  past month adds up the way it did then; a change applies from its start month on.

Members change piggy banks by accepting Piglet's proposals (``proposals.py``); ``clean``
validates a change both when it's proposed and again when it's applied.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

from . import queries
from .db import now, transaction
from .ids import check_id, new_id
from .scope import Scope
from .spaces import AccessError, audit, require_member

LEFTOVER = ("reset", "rollover", "put_toward")
CATEGORY_GROUPS = ("needs", "wants", "savings", "other")  # what a new category can be
MAX_PIGGY_BANKS = 20
MAX_CATEGORIES = 30
NAME_MAX = 40
LEFTOVER_TO_MAX = 60
ROLLOVER_MONTHS = 24  # how far back a rollover chain is followed


class PiggyBankError(ValueError):
    """A change that can't be made. The message is safe to show."""


@dataclass
class Feeds:
    """Which piggy banks each category feeds in each month (only piggy banks that exist then,
    with the categories they had then)."""
    db: sqlite3.Connection
    space_id: str
    versions: dict[str, list[sqlite3.Row]]  # piggy bank -> its piggy_bank_amounts rows, oldest first
    _active: dict[str, set[str]]
    _by: dict[str, dict[str, list[str]]]

    @classmethod
    def load(cls, db: sqlite3.Connection, space_id: str) -> Feeds:
        return cls(db, space_id, _versions(db, space_id), {}, {})

    def active(self, month: str) -> set[str]:
        if month not in self._active:
            self._active[month] = {b["id"] for b in _active(self.db, self.space_id, month)}
        return self._active[month]

    def by_category(self, month: str) -> dict[str, list[str]]:
        """category -> the piggy banks it feeds in ``month``, in display order."""
        if month not in self._by:
            by: dict[str, list[str]] = defaultdict(list)
            for b in _active(self.db, self.space_id, month):
                for cid in json.loads(b["category_ids"]):
                    by[cid].append(b["id"])
            self._by[month] = by
        return self._by[month]

    def candidates(self, category_id: str | None, month: str) -> list[str]:
        return list(self.by_category(month).get(category_id or "", []))

    def resolve(self, category_id: str | None, assigned: str | None, month: str) -> str | None:
        """The piggy bank a purchase counts toward: the one someone sorted it into (if it exists
        that month), else its category's, SORT if several share the category, None if none do."""
        if assigned is not None and assigned in self.active(month):
            return assigned
        c = self.candidates(category_id, month)
        if len(c) <= 1:
            return c[0] if c else None
        return assigned if assigned in c else SORT


SORT = "?"  # resolve(): in a shared category and not sorted yet
SPLIT = "!split"  # _spent_between's "category" for a split purchase's parts (splits.py): each goes where it says
_NOT_SPLIT = "NOT EXISTS (SELECT 1 FROM transaction_splits s WHERE s.transaction_id = t.id)"
# The day a purchase counts on: its own date, or the first of the month a bill paid early is for
# (recurring.refresh sets budget_date).
ON = "COALESCE(t.budget_date, t.date)"


@dataclass(frozen=True)
class Item:
    """One piggy bank to create or update, validated."""
    piggy_bank_id: str | None  # None: a new piggy bank
    name: str
    emoji: str | None
    amount_minor: int
    category_ids: tuple[str, ...]
    new_categories: tuple[tuple[str, str], ...]  # (name, group) to create
    leftover: str
    leftover_to: str | None
    leftover_goal_id: str | None = None  # put_toward one of the space's pool goals


# ------------------------------------------------------------------ months --

def first_month(db: sqlite3.Connection, space_id: str) -> str | None:
    """The space's first budget month ('YYYY-MM'): when its earliest piggy bank began. A first month
    usually starts partway through and won't line up with the plan, so alerts go easy on it."""
    return db.execute("SELECT min(a.effective_from) FROM piggy_bank_amounts a JOIN piggy_banks p ON p.id = a.piggy_bank_id "
                      "WHERE p.space_id = ? AND p.kind = 'spend'", (space_id,)).fetchone()[0]


def check_month(month: Any) -> str:
    try:
        queries._month_bounds(month)
    except queries.QueryError:
        raise PiggyBankError("month must be YYYY-MM") from None
    return month


def add_months(month: str, n: int) -> str:
    y, m = divmod(int(month[:4]) * 12 + int(month[5:]) - 1 + n, 12)
    return f"{y:04d}-{m + 1:02d}"


def month_label(month: str) -> str:
    return date.fromisoformat(month + "-01").strftime("%B %Y")


def fmt(minor: int, currency: str) -> str:
    """$800 or $812.50 (whole dollars without cents)."""
    exp = 0 if currency in ("JPY", "KRW") else 2
    value = abs(minor) / (10 ** exp)
    body = f"{value:,.0f}" if minor % (10 ** exp) == 0 else f"{value:,.{exp}f}"
    sign = "-" if minor < 0 else ""
    return f"{sign}${body}" if currency == "USD" else f"{sign}{body} {currency}"


def label(row: Any) -> str:
    return row["name"]


# ------------------------------------------------------------------- reads --

def _active(db: sqlite3.Connection, space_id: str, month: str) -> list[sqlite3.Row]:
    """Piggy banks that exist in ``month``, with that month's amount, leftover rule and categories."""
    return db.execute(
        """SELECT p.id, p.space_id, p.name, p.emoji, p.position, p.removed_from, p.created_by, p.created_at,
                  a.amount_minor, a.leftover, a.leftover_to, a.category_ids, a.leftover_goal_id,
                  (SELECT g.name FROM piggy_banks g WHERE g.id = a.leftover_goal_id) AS leftover_goal,
                  (SELECT min(effective_from) FROM piggy_bank_amounts WHERE piggy_bank_id = p.id) AS since
           FROM piggy_banks p
           JOIN piggy_bank_amounts a ON a.piggy_bank_id = p.id
            AND a.effective_from = (SELECT max(effective_from) FROM piggy_bank_amounts
                                    WHERE piggy_bank_id = p.id AND effective_from <= ?)
           WHERE p.space_id = ? AND p.kind = 'spend' AND (p.removed_from IS NULL OR p.removed_from > ?)
           ORDER BY p.position, p.id""", (month, space_id, month)).fetchall()


def _versions(db: sqlite3.Connection, space_id: str) -> dict[str, list[sqlite3.Row]]:
    out: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in db.execute("SELECT * FROM piggy_bank_amounts WHERE space_id = ? ORDER BY effective_from",
                        (space_id,)):
        out[r["piggy_bank_id"]].append(r)
    return out


def _version(versions: list[sqlite3.Row], month: str) -> sqlite3.Row | None:
    """The piggy_bank_amounts row in effect in ``month``."""
    return next((v for v in reversed(versions) if v["effective_from"] <= month), None)


def status(db: sqlite3.Connection, scope: Scope, month: str) -> dict[str, Any]:
    """Each piggy bank for ``month``: its amount, moves, what rolled over, spent and left, plus
    spending in categories no piggy bank covers."""
    check_month(month)
    sid = scope.space_id
    currency = db.execute("SELECT currency FROM spaces WHERE id = ?", (sid,)).fetchone()["currency"]
    banks = _active(db, sid, month)
    names = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM categories WHERE space_id = ?", (sid,))}
    feeds = Feeds.load(db, sid)
    # Last month's leftover rolls in only if last month's rule was rollover (each month keeps
    # the rule it had).
    prev = add_months(month, -1)
    rolling = {b["id"]: b["since"] for b in banks if b["since"] < month
               and (v := _version(feeds.versions[b["id"]], prev)) is not None and v["leftover"] == "rollover"}
    first = max(min(rolling.values()), add_months(month, -ROLLOVER_MONTHS)) if rolling else month
    spent = _spent_by_category(db, scope, first, month)

    by_bank: dict[tuple[str, str], int] = defaultdict(int)
    unassigned: dict[str, int] = defaultdict(int)
    for (cid, m, assigned), (minor, _) in spent.items():
        pig = feeds.resolve(cid, assigned, m)
        if pig is None:
            if m == month:
                unassigned[cid] += minor
        elif pig != SORT:  # waiting to be sorted: counts nowhere yet
            by_bank[(pig, m)] += minor
    sorting = [(minor, n) for (cid, m, assigned), (minor, n) in spent.items()
               if m == month and feeds.resolve(cid, assigned, m) == SORT]
    # Refunds reduce spending, but a month's refunds from earlier purchases can only refill a
    # piggy bank to full, never past it.
    by_bank = defaultdict(int, {k: max(0, v) for k, v in by_bank.items()})
    moves = _moves(db, sid, first, month)

    rows = []
    for b in banks:
        carried = _carried(feeds.versions[b["id"]], b, month, by_bank, moves) if b["id"] in rolling else 0
        moved = moves.get((b["id"], month), 0)
        available = b["amount_minor"] + moved + carried
        s = by_bank.get((b["id"], month), 0)
        rows.append({
            "id": b["id"], "name": b["name"], "kind": "spend",
            "categories": sorted(({"id": cid, "name": names.get(cid, ""),
                                   "shared": len(feeds.candidates(cid, month)) > 1}
                                  for cid in json.loads(b["category_ids"])), key=lambda c: c["name"]),
            "monthly_minor": b["amount_minor"], "moved_minor": moved, "carried_minor": carried,
            "available_minor": available, "spent_minor": s, "left_minor": available - s,
            "leftover": b["leftover"], "leftover_to": b["leftover_goal"] or b["leftover_to"],
            "leftover_goal_id": b["leftover_goal_id"] if b["leftover"] == "put_toward" else None,
        })
    other = sorted(({"category_id": cid, "category": names.get(cid, "Uncategorized"), "spent_minor": v}
                    for cid, v in unassigned.items() if v > 0), key=lambda r: -r["spent_minor"])
    starts = None
    if not rows:  # set up to start in a later month?
        starts = db.execute("SELECT min(a.effective_from) FROM piggy_bank_amounts a JOIN piggy_banks p "
                            "ON p.id = a.piggy_bank_id WHERE p.space_id = ? AND p.kind = 'spend' AND p.removed_from IS NULL "
                            "AND a.effective_from > ?", (sid, month)).fetchone()[0]
    return {"month": month, "currency": currency, "piggy_banks": rows, "starts": starts,
            "unassigned_minor": sum(r["spent_minor"] for r in other), "unassigned": other,
            # purchases in shared categories nobody has sorted yet (they count toward nothing)
            "to_sort": {"count": sum(n for _, n in sorting), "minor": sum(max(0, v) for v, _ in sorting)}}


def detail(db: sqlite3.Connection, scope: Scope, piggy_bank_id: str, month: str) -> dict[str, Any] | None:
    """One piggy bank for ``month``: its status row, the purchases that fed it (left-out ones
    included and flagged), and the month's moves. None if it doesn't exist in that month."""
    st = status(db, scope, month)
    row = next((r for r in st["piggy_banks"] if r["id"] == piggy_bank_id), None)
    if row is None:
        return None
    start, end = queries._month_bounds(month)
    where, params = scope.sql("a.id")
    # Its own categories count in full; a category it shares with other piggy banks counts only
    # for purchases sorted into this one.
    own = [c["id"] for c in row["categories"] if not c["shared"]]
    active = list(Feeds.load(db, scope.space_id).active(month))
    # Purchases sorted into it count whatever their category.
    purchases = [dict(r) for r in db.execute(
        f"""SELECT t.id, t.date, t.budget_date, t.pending, t.amount_minor, COALESCE(t.merchant_name, t.raw_description) AS merchant,
                   t.category_id, c.name AS category, a.name AS account, a.mask, t.budget_excluded,
                   t.piggy_bank_id IS NOT NULL AND t.piggy_bank_id IN (SELECT value FROM json_each(?)) AS sorted
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND a.visibility = 'shared' AND a.include_in_budget = 1
              AND {queries._SPENDING_WHERE} AND {ON} BETWEEN ? AND ? AND {_NOT_SPLIT}
              AND (t.piggy_bank_id = ?
                   OR (t.category_id IN (SELECT value FROM json_each(?))
                       AND (t.piggy_bank_id IS NULL OR t.piggy_bank_id NOT IN (SELECT value FROM json_each(?)))))
            ORDER BY t.date DESC, t.id DESC""",
        [_json(active), *params, start, end, piggy_bank_id, _json(own), _json(active)])]
    # A split purchase is listed under each of its piggy banks, by its part here.
    purchases += [{**dict(r), "split": True} for r in db.execute(
        f"""SELECT t.id, t.date, t.budget_date, t.pending, -s.amount_minor AS amount_minor, t.amount_minor AS total_minor,
                   COALESCE(t.merchant_name, t.raw_description) AS merchant, t.category_id, c.name AS category,
                   a.name AS account, a.mask, t.budget_excluded, 1 AS sorted
            FROM transaction_splits s JOIN transactions t ON t.id = s.transaction_id
            JOIN accounts a ON a.id = t.account_id LEFT JOIN categories c ON c.id = t.category_id
            WHERE s.piggy_bank_id = ? AND {where} AND a.visibility = 'shared' AND a.include_in_budget = 1
              AND {queries._SPENDING_WHERE} AND {ON} BETWEEN ? AND ?""",
        [piggy_bank_id, *params, start, end])]
    purchases.sort(key=lambda p: (p["date"], p["id"]), reverse=True)
    for p in purchases:  # each split purchase's parts, for the editor
        if p.get("split"):
            p["parts"] = [dict(r) for r in db.execute(
                "SELECT s.piggy_bank_id, b.name, s.amount_minor FROM transaction_splits s JOIN piggy_banks b "
                "ON b.id = s.piggy_bank_id WHERE s.transaction_id = ? ORDER BY s.rowid", (p["id"],))]
    moves = [{"amount_minor": r["amount_minor"] if r["to_id"] == piggy_bank_id else -r["amount_minor"],
              "other": r["other"], "by": r["by"], "created_at": r["created_at"]}
             for r in db.execute(
                 """SELECT m.*, p.name AS other, u.display_name AS by FROM piggy_bank_moves m
                    JOIN piggy_banks p ON p.id = CASE WHEN m.to_id = :pig THEN m.from_id ELSE m.to_id END
                    JOIN users u ON u.id = m.created_by
                    WHERE m.space_id = :sid AND m.month = :month AND :pig IN (m.from_id, m.to_id)
                    ORDER BY m.id""", {"pig": piggy_bank_id, "sid": scope.space_id, "month": month})]
    return {"month": month, "currency": st["currency"], "piggy_bank": row, "purchases": purchases, "moves": moves}


def to_sort(db: sqlite3.Connection, scope: Scope, month: str, txn_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Purchases in ``month`` in a category several piggy banks share that nobody has sorted
    yet, each with the piggy banks it could go in (``suggested``: where the same merchant went
    last time). Refunds too (positive amounts): one that matched an earlier sorted purchase
    already went where it did (sync.py), and any other has to be placed like a purchase. Only
    the space's budget accounts, like everything else here."""
    check_month(month)
    start, end = queries._month_bounds(month)
    feeds = Feeds.load(db, scope.space_id)
    shared = [cid for cid, banks in feeds.by_category(month).items() if len(banks) > 1]
    if not shared:
        return []
    where, params = scope.sql("a.id")
    rows = db.execute(
        f"""SELECT t.id, t.date, t.pending, t.amount_minor, t.currency, t.category_id, t.piggy_bank_id,
                   t.merchant_name, COALESCE(t.merchant_name, t.raw_description) AS merchant,
                   c.name AS category, a.name AS account, a.mask
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND a.visibility = 'shared' AND a.include_in_budget = 1
              AND {queries._SPENDING_WHERE} AND t.budget_excluded = 0 AND t.amount_minor != 0
              AND {ON} BETWEEN ? AND ? AND t.category_id IN (SELECT value FROM json_each(?)) AND {_NOT_SPLIT}
              {"AND t.id IN (SELECT value FROM json_each(?))" if txn_ids is not None else ""}
            ORDER BY t.date DESC, t.id DESC""",
        [*params, start, end, _json(shared), *([_json(txn_ids)] if txn_ids is not None else [])]).fetchall()
    names = {b["id"]: b["name"] for b in _active(db, scope.space_id, month)}
    out = []
    for r in rows:
        options = feeds.candidates(r["category_id"], month)
        if r["piggy_bank_id"] in names:  # already sorted (into one of these or any other)
            continue
        out.append({"id": r["id"], "date": r["date"], "pending": bool(r["pending"]), "amount_minor": r["amount_minor"],
                    "currency": r["currency"], "merchant": r["merchant"], "category": r["category"],
                    "account": r["account"], "mask": r["mask"],
                    "options": [{"id": p, "name": names[p]} for p in options],
                    "suggested": _suggest(db, scope, r["merchant_name"], options)})
    return out


def _suggest(db: sqlite3.Connection, scope: Scope, merchant: str | None, options: list[str]) -> str | None:
    """Where this merchant's last sorted purchase went, if that's one of the options. Only the
    scope's shared budget accounts count, like the purchases being sorted."""
    if not merchant:
        return None
    where, params = scope.sql("a.id")
    row = db.execute(f"""SELECT t.piggy_bank_id FROM transactions t JOIN accounts a ON a.id = t.account_id
                         WHERE t.space_id = ? AND {where} AND a.visibility = 'shared' AND a.include_in_budget = 1
                           AND t.merchant_name = ? AND t.piggy_bank_id IS NOT NULL AND t.removed_at IS NULL
                         ORDER BY t.updated_at DESC LIMIT 1""",
                     [scope.space_id, *params, merchant]).fetchone()
    return row["piggy_bank_id"] if row and row["piggy_bank_id"] in options else None


def sort(db: sqlite3.Connection, scope: Scope, actor_id: str, txn_id: str, piggy_bank_id: str | None) -> tuple[str, str | None]:
    """Say which piggy bank a purchase came from: one its category's piggy banks share, or any
    other (that choice wins over its category). None goes back to what its category feeds. A
    pending purchase that has posted since is followed to its posted row. Returns (transaction
    id, piggy bank name or None)."""
    require_member(db, scope.space_id, actor_id)
    where, params = scope.sql("a.id")
    sql = f"""SELECT t.id, {ON} AS date, t.category_id, t.removed_at, t.account_id, t.provider_txn_id
              FROM transactions t JOIN accounts a ON a.id = t.account_id
              WHERE {{match}} AND {where} AND a.visibility = 'shared' AND a.include_in_budget = 1"""
    t = db.execute(sql.format(match="t.id = ?"), [txn_id, *params]).fetchone()
    if t is not None and t["removed_at"] is not None:
        t = db.execute(sql.format(match="t.account_id = ? AND t.pending_provider_txn_id = ? AND t.removed_at IS NULL"),
                       [t["account_id"], t["provider_txn_id"], *params]).fetchone()
    if t is None:
        raise PiggyBankError("purchase not found")
    month = t["date"][:7]
    bank = _bank(db, scope.space_id, piggy_bank_id, month) if piggy_bank_id else None
    if bank is not None and bank["id"] not in Feeds.load(db, scope.space_id).active(month):
        raise PiggyBankError(f"{bank['name']} doesn't exist in {month_label(month)}")
    with transaction(db):
        db.execute("UPDATE transactions SET piggy_bank_id = ?, piggy_bank_sorted_by = ?, updated_at = ? WHERE id = ?",
                   (bank["id"] if bank else None, actor_id if bank else None, now(), t["id"]))
        audit(db, scope.space_id, actor_id, "purchase_sorted", transaction_id=t["id"],
              piggy_bank_id=bank["id"] if bank else None)
    return t["id"], bank["name"] if bank else None


def _spent_by_category(db: sqlite3.Connection, scope: Scope, first: str,
                       last: str) -> dict[tuple[str, str, str | None], tuple[int, int]]:
    """Spending and the number of purchases and refunds per (category, month, piggy bank it was
    sorted into) on the space's budget accounts. Transfers and income don't count; refunds
    reduce spending."""
    start, _ = queries._month_bounds(first)
    _, end = queries._month_bounds(last)
    return _spent_between(db, scope, start, end)


def spent_between(db: sqlite3.Connection, scope: Scope, month: str, start: str, end: str) -> dict[str, int]:
    """What each piggy bank counted from ``start`` to ``end`` (dates within ``month``), by the same
    rules as ``status``: sorting, left-out purchases, refunds and the categories it had that month.
    Not floored at zero (refunds can make it negative); a waiting-to-be-sorted purchase counts
    nowhere. For the week and pay period views (piggy_views.py)."""
    check_month(month)
    if not (start[:7] == end[:7] == month):
        raise PiggyBankError("dates must be in the month")
    feeds = Feeds.load(db, scope.space_id)
    out: dict[str, int] = defaultdict(int)
    for (cid, m, assigned), (minor, _) in _spent_between(db, scope, start, end).items():
        pig = feeds.resolve(cid, assigned, m)
        if pig is not None and pig != SORT:
            out[pig] += minor
    return dict(out)


def _spent_between(db: sqlite3.Connection, scope: Scope, start: str,
                   end: str) -> dict[tuple[str, str, str | None], tuple[int, int]]:
    where, params = scope.sql("a.id")
    budget = (f"t.account_id IN (SELECT a.id FROM accounts a WHERE {where} AND a.visibility = 'shared' "
              f"AND a.include_in_budget = 1) AND {queries._SPENDING_WHERE} AND t.budget_excluded = 0 "
              f"AND {ON} BETWEEN ? AND ?")
    rows = db.execute(
        f"""SELECT t.category_id, substr({ON}, 1, 7) AS month, t.piggy_bank_id,
                   -sum(t.amount_minor) AS spent, sum(t.amount_minor != 0) AS n
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {budget} AND {_NOT_SPLIT}
            GROUP BY t.category_id, month, t.piggy_bank_id
            UNION ALL
            SELECT '{SPLIT}', substr({ON}, 1, 7) AS month, s.piggy_bank_id, sum(s.amount_minor), count(*)
            FROM transaction_splits s JOIN transactions t ON t.id = s.transaction_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {budget} GROUP BY month, s.piggy_bank_id""", [*params, start, end, *params, start, end]).fetchall()
    return {(r["category_id"], r["month"], r["piggy_bank_id"]): (r["spent"], r["n"]) for r in rows if r["category_id"]}


USUAL_MONTHS = 3  # by_account's "usual month": the average of this many months before


def by_account(db: sqlite3.Connection, scope: Scope, month: str) -> dict[str, Any]:
    """Where each piggy bank's spending happens: on which card, or from which checking account
    (bills paid directly), in ``month`` and in a usual month (the average of the USUAL_MONTHS
    before it, counted by this month's piggy banks), by the same rules as ``status``. Spending no
    piggy bank counts is listed too.
    Only shared, budget accounts count, as for piggy banks, so every member sees the same."""
    check_month(month)
    sid = scope.space_id
    first = add_months(month, -USUAL_MONTHS)
    start, _ = queries._month_bounds(first)
    _, end = queries._month_bounds(month)
    feeds = Feeds.load(db, sid)
    where, params = scope.sql("a.id")
    budget = (f"t.account_id IN (SELECT a.id FROM accounts a WHERE {where} AND a.visibility = 'shared' "
              f"AND a.include_in_budget = 1) AND {queries._SPENDING_WHERE} AND t.budget_excluded = 0 "
              f"AND {ON} BETWEEN ? AND ?")
    rows = db.execute(
        f"""SELECT t.account_id, t.category_id, substr({ON}, 1, 7) AS month, t.piggy_bank_id,
                   -sum(t.amount_minor) AS spent
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {budget} AND {_NOT_SPLIT}
            GROUP BY t.account_id, t.category_id, month, t.piggy_bank_id
            UNION ALL
            SELECT t.account_id, '{SPLIT}', substr({ON}, 1, 7) AS month, s.piggy_bank_id, sum(s.amount_minor)
            FROM transaction_splits s JOIN transactions t ON t.id = s.transaction_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {budget} GROUP BY t.account_id, month, s.piggy_bank_id""",
        [*params, start, end, *params, start, end]).fetchall()
    spent: dict[tuple[str | None, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        # Earlier months go by this month's piggy banks: where that spending would land today.
        pig = feeds.resolve(r["category_id"], r["piggy_bank_id"], month) if r["category_id"] else None
        spent[(None if pig in (None, SORT) else pig, r["account_id"])][r["month"]] += r["spent"]
    accts = {r["id"]: r for r in db.execute("SELECT id, name, mask, type FROM accounts WHERE space_id = ?", (sid,))}
    names = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM piggy_banks WHERE space_id = ?", (sid,))}
    out: dict[str | None, dict[str, Any]] = {}
    for (pig, aid), by_month in spent.items():
        usual = round(sum(by_month.get(add_months(month, -i), 0) for i in range(1, USUAL_MONTHS + 1)) / USUAL_MONTHS)
        now_ = by_month.get(month, 0)
        if usual <= 0 and now_ <= 0:
            continue
        a = accts[aid]
        entry = out.setdefault(pig, {"piggy_bank_id": pig, "name": names.get(pig, "") if pig else None, "accounts": []})
        entry["accounts"].append({"account_id": aid, "account": a["name"] + (f" ••{a['mask']}" if a["mask"] else ""),
                                  "type": a["type"], "this_month_minor": max(0, now_), "usual_month_minor": max(0, usual)})
    for e in out.values():
        e["accounts"].sort(key=lambda x: -x["usual_month_minor"])
    return {"month": month, "usual_months": [add_months(month, -i) for i in range(USUAL_MONTHS, 0, -1)],
            "piggy_banks": [v for k, v in out.items() if k is not None],
            "not_in_a_piggy_bank": out.get(None, {"accounts": []})["accounts"]}


def _moves(db: sqlite3.Connection, space_id: str, first: str, last: str) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = defaultdict(int)
    for r in db.execute("SELECT from_id, to_id, month, amount_minor FROM piggy_bank_moves "
                        "WHERE space_id = ? AND month BETWEEN ? AND ?", (space_id, first, last)):
        out[(r["from_id"], r["month"])] -= r["amount_minor"]
        out[(r["to_id"], r["month"])] += r["amount_minor"]
    return out


def _carried(versions: list[sqlite3.Row], bank: sqlite3.Row, month: str,
             spent: dict[tuple[str, str], int], moves: dict[tuple[str, str], int]) -> int:
    """What rolled into ``month``: each earlier month's leftover, never less than zero (going
    over shows red; it doesn't come out of next month), carried only out of months whose rule
    was rollover (a month with another rule starts the chain again)."""
    m = max(bank["since"], add_months(month, -ROLLOVER_MONTHS))
    carried = 0
    while m < month:
        v = _version(versions, m)
        amount = v["amount_minor"] if v else 0
        left = amount + moves.get((bank["id"], m), 0) + carried - spent.get((bank["id"], m), 0)
        carried = max(0, left) if v is not None and v["leftover"] == "rollover" else 0
        m = add_months(m, 1)
    return carried


# -------------------------------------------------------------- validation --

def _name(value: Any, what: str, limit: int = NAME_MAX) -> str:
    s = " ".join(str(value or "").split())
    if not s or len(s) > limit:
        raise PiggyBankError(f"{what} must be 1-{limit} characters")
    return s


def _leftover_goal(db: sqlite3.Connection, space_id: str, goal_id: Any) -> sqlite3.Row:
    """A goal leftovers can go toward: one of the space's own savings goals that draws on the shared
    accounts (a pool goal, goals.py). A private goal or one measured on a single account can't: the
    budget is the space's, and only a pool goal holds set-aside money."""
    try:
        gid = check_id(goal_id, "pig")
    except ValueError:
        raise PiggyBankError("leftover_goal_id must be a goal id from goals") from None
    row = db.execute("SELECT id, name, kind, account_id, audience_user_id FROM piggy_banks WHERE id = ? "
                     "AND space_id = ? AND kind != 'spend' AND removed_from IS NULL AND audience_user_id IS NULL",
                     (gid, space_id)).fetchone()
    if row is None:
        raise PiggyBankError("goal not found: leftovers can go toward one of the space's goals")
    if row["kind"] != "save" or row["account_id"] is not None:
        raise PiggyBankError(f"leftovers can only go toward a savings goal set aside from the shared accounts, "
                             f"and {row['name']} isn't one")
    return row


def _bank(db: sqlite3.Connection, space_id: str, piggy_bank_id: Any, month: str | None = None) -> sqlite3.Row:
    """A piggy bank that isn't removed (or, given ``month``, still exists in that month)."""
    try:
        pid = check_id(piggy_bank_id, "pig")
    except ValueError:
        raise PiggyBankError("piggy_bank_id must be an id from piggy_banks") from None
    row = db.execute("SELECT * FROM piggy_banks WHERE id = ? AND space_id = ? AND kind = 'spend' "
                     "AND (removed_from IS NULL OR removed_from > ?)", (pid, space_id, month or "9999-99")).fetchone()
    if row is None:
        raise PiggyBankError("piggy bank not found")
    return row


def clean(db: sqlite3.Connection, space_id: str, raw_items: Any, amounts_minor: list[int]) -> list[Item]:
    """Validate piggy banks to create or update. ``amounts_minor`` are the items' monthly
    amounts, already converted to minor units by the caller."""
    if not isinstance(raw_items, list) or not raw_items:
        raise PiggyBankError("list at least one piggy bank")
    items: list[Item] = []
    seen_names: set[str] = set()
    for raw, amount in zip(raw_items, amounts_minor, strict=True):
        if not isinstance(raw, dict):
            raise PiggyBankError("each piggy bank must be an object")
        existing = _bank(db, space_id, raw["piggy_bank_id"]) if raw.get("piggy_bank_id") else None
        name = _name(raw.get("name") or (existing["name"] if existing else ""), "name")
        if existing is None:  # a name that's already a piggy bank updates that one
            existing = db.execute("SELECT * FROM piggy_banks WHERE space_id = ? AND name = ? COLLATE NOCASE "
                                  "AND kind = 'spend' AND removed_from IS NULL", (space_id, name)).fetchone()
        if name.lower() in seen_names:
            raise PiggyBankError(f"“{name}” is listed twice")
        seen_names.add(name.lower())
        # Against the space's piggy banks and goals; someone's private goal never clashes (or shows).
        clash = db.execute("SELECT id FROM piggy_banks WHERE space_id = ? AND name = ? COLLATE NOCASE "
                           "AND removed_from IS NULL AND audience_user_id IS NULL", (space_id, name)).fetchone()
        if clash and (existing is None or clash["id"] != existing["id"]):
            raise PiggyBankError(f"there's already a piggy bank called “{name}”")
        emoji = None  # piggy banks are drawn as pigs, no emoji (the column stays for old rows)
        if not isinstance(amount, int) or amount < 0:
            raise PiggyBankError("monthly_amount must be zero or more")
        leftover = raw.get("leftover") or "reset"
        if leftover not in LEFTOVER:
            raise PiggyBankError("leftover must be reset, rollover or put_toward")
        leftover_to, leftover_goal = None, None
        if leftover == "put_toward" and raw.get("leftover_goal_id"):
            goal = _leftover_goal(db, space_id, raw["leftover_goal_id"])
            leftover_to, leftover_goal = goal["name"], goal["id"]
        elif leftover == "put_toward":
            leftover_to = _name(raw.get("leftover_to"), "leftover_to (where leftovers go)", LEFTOVER_TO_MAX)

        cat_ids: list[str] = []
        for cid in raw.get("category_ids") or []:
            try:
                cid = check_id(cid, "cat")
            except ValueError:
                raise PiggyBankError("category_ids must be ids from the categories tool") from None
            row = db.execute("SELECT name, grp FROM categories WHERE id = ? AND space_id = ? AND archived = 0",
                             (cid, space_id)).fetchone()
            if row is None:
                raise PiggyBankError("category not found")
            if row["grp"] in ("income", "transfer"):
                raise PiggyBankError(f"{row['name']} isn't spending, so it can't feed a piggy bank")
            cat_ids.append(cid)
        new_cats: list[tuple[str, str]] = []
        for nc in raw.get("new_categories") or []:
            if not isinstance(nc, dict):
                raise PiggyBankError("each new category must be an object")
            cname = _name(nc.get("name"), "a new category's name")
            group = nc.get("group") or "wants"
            if group not in CATEGORY_GROUPS:
                raise PiggyBankError("a new category's group must be needs, wants, savings or other")
            row = db.execute("SELECT id, grp, archived FROM categories WHERE space_id = ? AND name = ? "
                             "COLLATE NOCASE", (space_id, cname)).fetchone()
            if row is not None:  # already exists: use it
                if row["archived"] or row["grp"] in ("income", "transfer"):
                    raise PiggyBankError(f"the category “{cname}” can't feed a piggy bank")
                cat_ids.append(row["id"])
            elif cname.lower() not in {n.lower() for n, _ in new_cats}:
                new_cats.append((cname, group))
        cat_ids = list(dict.fromkeys(cat_ids))
        if len(cat_ids) + len(new_cats) > MAX_CATEGORIES:
            raise PiggyBankError(f"at most {MAX_CATEGORIES} categories per piggy bank")
        items.append(Item(existing["id"] if existing else None, name, emoji, amount, tuple(cat_ids),
                          tuple(new_cats), leftover, leftover_to, leftover_goal))
    active = db.execute("SELECT count(*) FROM piggy_banks WHERE space_id = ? AND kind = 'spend' AND removed_from IS NULL",
                        (space_id,)).fetchone()[0]
    if active + sum(1 for i in items if i.piggy_bank_id is None) > MAX_PIGGY_BANKS:
        raise PiggyBankError(f"a space can have at most {MAX_PIGGY_BANKS} piggy banks")
    return items


# ------------------------------------------------------------------ writes --

def save(db: sqlite3.Connection, space_id: str, actor_id: str, items: list[Item], start_month: str,
         *, in_order: bool = False) -> list[str]:
    """Create or update piggy banks; amounts, leftover rules and categories apply from
    ``start_month`` on, and earlier months keep what they had. Each listed piggy bank's
    categories become exactly the ones listed (a category another piggy bank also lists is
    shared between them). ``in_order``: they show in the order listed, ahead
    of the rest (the first three show on the home screen)."""
    check_month(start_month)
    require_member(db, space_id, actor_id)
    ids = []
    with transaction(db):
        for it in items:
            pid = it.piggy_bank_id
            if pid is None:
                pid = new_id("pig")
                pos = db.execute("SELECT coalesce(max(position), -1) + 1 FROM piggy_banks WHERE space_id = ?",
                                 (space_id,)).fetchone()[0]
                try:
                    db.execute("INSERT INTO piggy_banks (id, space_id, name, emoji, position, leftover, leftover_to, "
                               "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (pid, space_id, it.name, it.emoji, pos, it.leftover, it.leftover_to, actor_id, now()))
                except sqlite3.IntegrityError:
                    raise PiggyBankError(f"there's already a piggy bank called “{it.name}”") from None
            else:
                db.execute("UPDATE piggy_banks SET name = ?, emoji = ?, leftover = ?, leftover_to = ? WHERE id = ?",
                           (it.name, it.emoji, it.leftover, it.leftover_to, pid))
            cat_ids = list(it.category_ids)
            for cname, group in it.new_categories:
                row = db.execute("SELECT id FROM categories WHERE space_id = ? AND name = ? COLLATE NOCASE",
                                 (space_id, cname)).fetchone()
                if row is None:
                    cid = new_id("cat")
                    db.execute("INSERT INTO categories (id, space_id, key, name, grp) VALUES (?, ?, NULL, ?, ?)",
                               (cid, space_id, cname, group))
                    cat_ids.append(cid)
                else:
                    cat_ids.append(row["id"])
            cat_ids = list(dict.fromkeys(cat_ids))
            db.execute("INSERT INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, amount_minor, "
                       "leftover, leftover_to, leftover_goal_id, category_ids, created_by, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT (piggy_bank_id, effective_from) DO UPDATE SET amount_minor = excluded.amount_minor, "
                       "leftover = excluded.leftover, leftover_to = excluded.leftover_to, "
                       "leftover_goal_id = excluded.leftover_goal_id, "
                       "category_ids = excluded.category_ids, created_by = excluded.created_by",
                       (pid, space_id, start_month, it.amount_minor, it.leftover, it.leftover_to, it.leftover_goal_id,
                        _json(cat_ids), actor_id, now()))
            # A change already scheduled for a later month keeps its amount but takes the new
            # rule and categories, which apply from start_month on.
            db.execute("UPDATE piggy_bank_amounts SET leftover = ?, leftover_to = ?, leftover_goal_id = ?, category_ids = ? "
                       "WHERE piggy_bank_id = ? AND effective_from > ?",
                       (it.leftover, it.leftover_to, it.leftover_goal_id, _json(cat_ids), pid, start_month))
            # The latest categories, for the categories list (months read the row above).
            db.execute("DELETE FROM piggy_bank_categories WHERE piggy_bank_id = ? AND category_id NOT IN "
                       "(SELECT value FROM json_each(?))", (pid, _json(cat_ids)))
            for cid in cat_ids:
                db.execute("INSERT INTO piggy_bank_categories (category_id, piggy_bank_id, space_id) VALUES (?, ?, ?) "
                           "ON CONFLICT DO NOTHING", (cid, pid, space_id))
            ids.append(pid)
        if in_order:
            rest = [r["id"] for r in db.execute("SELECT id FROM piggy_banks WHERE space_id = ? ORDER BY position, id",
                                                (space_id,)) if r["id"] not in ids]
            for pos, pid in enumerate([*ids, *rest]):
                db.execute("UPDATE piggy_banks SET position = ? WHERE id = ?", (pos, pid))
        audit(db, space_id, actor_id, "piggy_banks_saved", piggy_bank_ids=ids, effective_from=start_month)
    return ids


def remove(db: sqlite3.Connection, space_id: str, actor_id: str, piggy_bank_id: str, month: str) -> None:
    """Gone from ``month`` on; earlier months keep it. It only has to exist in ``month``, so a removal
    already set for a later month can be brought forward. Its categories stop counting toward it (a
    category it shared now goes wholly to the other piggy bank, or to several to sort between),
    and moves to or from it in those months are undone."""
    check_month(month)
    require_member(db, space_id, actor_id)
    with transaction(db):
        bank = _bank(db, space_id, piggy_bank_id, month)
        db.execute("UPDATE piggy_banks SET removed_from = ? WHERE id = ?", (month, bank["id"]))
        db.execute("DELETE FROM piggy_bank_moves WHERE (from_id = ? OR to_id = ?) AND month >= ?",
                   (bank["id"], bank["id"], month))
        audit(db, space_id, actor_id, "piggy_bank_removed", piggy_bank_id=bank["id"], removed_from=month)


def move(db: sqlite3.Connection, space_id: str, actor_id: str, *, month: str, from_id: str, to_id: str,
         amount_minor: int) -> str:
    """Move money from one piggy bank to another for ``month`` only."""
    check_month(month)
    require_member(db, space_id, actor_id)
    if not isinstance(amount_minor, int) or amount_minor <= 0:
        raise PiggyBankError("amount must be more than zero")
    with transaction(db):
        active = {b["id"] for b in _active(db, space_id, month)}
        a, b = _bank(db, space_id, from_id, month), _bank(db, space_id, to_id, month)
        if a["id"] == b["id"]:
            raise PiggyBankError("pick two different piggy banks")
        if a["id"] not in active or b["id"] not in active:
            raise PiggyBankError(f"both piggy banks need to exist in {month_label(month)}")
        mid = new_id("move")
        db.execute("INSERT INTO piggy_bank_moves (id, space_id, month, from_id, to_id, amount_minor, created_by, "
                   "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (mid, space_id, month, a["id"], b["id"], amount_minor, actor_id, now()))
        audit(db, space_id, actor_id, "piggy_bank_move", move_id=mid, month=month, amount_minor=amount_minor)
    return mid


def set_excluded(db: sqlite3.Connection, scope: Scope, actor_id: str, txn_ids: list[str], excluded: bool) -> int:
    """Leave purchases out of piggy banks, or count them again. Only ones the actor can see."""
    require_member(db, scope.space_id, actor_id)
    where, params = scope.sql("account_id")
    with transaction(db):
        n = db.execute(f"UPDATE transactions SET budget_excluded = ?, updated_at = ? WHERE removed_at IS NULL "
                       f"AND {where} AND id IN (SELECT value FROM json_each(?))",
                       [int(excluded), now(), *params, _json(list(dict.fromkeys(txn_ids)))]).rowcount
        audit(db, scope.space_id, actor_id, "transactions_excluded" if excluded else "transactions_included", count=n)
    return n


def _json(values: list[str]) -> str:
    return json.dumps(values)


# --------------------------------------------------------------- summaries --
# Proposal cards show these, built from validated values and database names, never model text.

def describe_save(db: sqlite3.Connection, space_id: str, items: list[Item], start_month: str, currency: str,
                  in_order: bool = False) -> str:
    lines = [f"Piggy banks from {month_label(start_month)}" + (", shown in this order:" if in_order else ":")]
    for it in items:
        names = [r["name"] for r in db.execute(
            "SELECT name FROM categories WHERE id IN (SELECT value FROM json_each(?)) ORDER BY name",
            (_json(list(it.category_ids)),))]
        names += [f"{n} (new)" for n, _ in it.new_categories]
        what = it.name
        line = f"• {'' if it.piggy_bank_id else 'New: '}{what}, {fmt(it.amount_minor, currency)}/month"
        line += f" ({', '.join(names)})" if names else " (no categories yet)"
        if it.leftover == "rollover":
            line += "; leftovers roll over"
        elif it.leftover == "put_toward" and it.leftover_goal_id:
            line += f"; leftovers are set aside for {it.leftover_to}"
        elif it.leftover == "put_toward":
            line += f"; leftovers go toward {it.leftover_to}"
        lines.append(line)
    return "\n".join(lines)


def card_save(db: sqlite3.Connection, space_id: str, items: list[Item], start_month: str, currency: str,
              in_order: bool = False) -> dict[str, Any]:
    """The proposal card's structured view of ``describe_save`` (built from the database, like the
    summary): each piggy bank's name, amount (and the amount it replaces), categories and leftover rule."""
    before = {b["id"]: b["amount_minor"] for b in _active(db, space_id, start_month)}
    rows = []
    for it in items:
        names = [r["name"] for r in db.execute(
            "SELECT name FROM categories WHERE id IN (SELECT value FROM json_each(?)) ORDER BY name",
            (_json(list(it.category_ids)),))] + [n for n, _ in it.new_categories]
        rows.append({"name": it.name, "new": it.piggy_bank_id is None, "amount_minor": it.amount_minor,
                     "was_minor": before.get(it.piggy_bank_id) if it.piggy_bank_id else None,
                     "categories": names, "leftover": it.leftover, "leftover_to": it.leftover_to,
                     "leftover_goal": bool(it.leftover_goal_id)})
    return {"kind": "piggy_banks", "month": start_month, "currency": currency, "items": rows, "in_order": in_order}


def card_move(db: sqlite3.Connection, space_id: str, month: str, from_id: str, to_id: str,
              amount_minor: int, currency: str) -> dict[str, Any]:
    a, b = _bank(db, space_id, from_id, month), _bank(db, space_id, to_id, month)
    return {"kind": "piggy_move", "month": month, "currency": currency, "from": a["name"], "to": b["name"],
            "amount_minor": amount_minor}


def card_remove(db: sqlite3.Connection, space_id: str, piggy_bank_id: str, month: str) -> dict[str, Any]:
    return {"kind": "remove_piggy_bank", "month": month, "name": _bank(db, space_id, piggy_bank_id, month)["name"]}


def describe_move(db: sqlite3.Connection, space_id: str, month: str, from_id: str, to_id: str,
                  amount_minor: int, currency: str) -> str:
    a, b = _bank(db, space_id, from_id, month), _bank(db, space_id, to_id, month)
    return f"Move {fmt(amount_minor, currency)} from {label(a)} to {label(b)} for {month_label(month)}"


def describe_remove(db: sqlite3.Connection, space_id: str, piggy_bank_id: str, month: str) -> str:
    b = _bank(db, space_id, piggy_bank_id, month)
    return f"Remove the {label(b)} piggy bank from {month_label(month)} on"



# ------------------------------------------------------------------- recap --

def recap(db: sqlite3.Connection, scope: Scope, month: str) -> dict[str, Any]:
    """How ``month`` ended for each piggy bank, and what happens to what was left: it resets,
    rolls into next month, or is put toward something (Piglet can't move money, so the recap
    says how much). Next month's amounts are the refill."""
    check_month(month)
    st = status(db, scope, month)
    nxt = status(db, scope, add_months(month, 1))
    rows = []
    for r in st["piggy_banks"]:
        left = r["left_minor"]
        rows.append({**{k: r[k] for k in ("id", "name", "available_minor", "spent_minor", "left_minor",
                                          "leftover", "leftover_to", "leftover_goal_id")},
                     "outcome": "over" if left < 0 else "under" if left > 0 else "even"})
    put_toward: dict[tuple[str, str | None], int] = defaultdict(int)
    for r in rows:
        if r["leftover"] == "put_toward" and r["left_minor"] > 0 and r["leftover_to"]:
            put_toward[(r["leftover_to"], r["leftover_goal_id"])] += r["left_minor"]
    return {
        "month": month, "next_month": nxt["month"], "currency": st["currency"], "piggy_banks": rows,
        "left_minor": sum(max(0, r["left_minor"]) for r in rows),
        "over_minor": sum(max(0, -r["left_minor"]) for r in rows),
        "rolled_over_minor": sum(r["left_minor"] for r in rows if r["leftover"] == "rollover" and r["left_minor"] > 0),
        # goal_id: set aside for that goal at the month's end (proactive.goal_leftovers says how much)
        "put_toward": [{"to": k[0], "goal_id": k[1], "minor": v}
                       for k, v in sorted(put_toward.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))],
        "refill": [{"id": r["id"], "name": r["name"], "available_minor": r["available_minor"],
                    "carried_minor": r["carried_minor"]} for r in nxt["piggy_banks"]],
    }
