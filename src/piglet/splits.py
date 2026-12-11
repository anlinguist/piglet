"""Splitting a purchase across piggy banks: a $300 Costco run as $220 of Groceries and $80 of Home.

A split purchase counts toward each piggy bank by its part (``piggy_banks._spent_between`` and
``by_account`` count the parts instead of the purchase; ``detail`` lists the purchase under each
piggy bank with its part; it's never "to sort"). The parts add up to the purchase, each more than
zero, each a spending piggy bank that exists in the purchase's month. Like sorting, a member does it
themselves from their own view (``PATCH /transactions/{id}`` with ``splits``), only for spending on
the space's shared budget accounts. An empty list ends the split: back to its category (or sort).

When the bank changes the amount (a tip added on posting), ``fit`` keeps the parts adding up by
changing the largest; if that can't work, the split ends. A posted purchase takes over its pending
one's parts (``move``).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .db import now, transaction
from .ids import check_id
from .piggy_banks import PiggyBankError, _active
from .scope import Scope
from .spaces import audit, require_member

MAX_PARTS = 6


def parts(db: sqlite3.Connection, txn_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(
        "SELECT s.piggy_bank_id, p.name, s.amount_minor FROM transaction_splits s JOIN piggy_banks p "
        "ON p.id = s.piggy_bank_id WHERE s.transaction_id = ? ORDER BY s.rowid", (txn_id,))]


def save(db: sqlite3.Connection, scope: Scope, actor_id: str, txn_id: Any, raw: Any) -> list[dict[str, Any]]:
    """Split a purchase in this person's view (or end its split with an empty list)."""
    require_member(db, scope.space_id, actor_id)
    try:
        tid = check_id(txn_id, "txn")
    except ValueError:
        raise PiggyBankError("purchase not found") from None
    where, params = scope.sql("a.id")
    t = db.execute(f"""SELECT t.* FROM transactions t JOIN accounts a ON a.id = t.account_id
                       WHERE t.id = ? AND t.space_id = ? AND t.removed_at IS NULL AND {where}
                         AND a.visibility = 'shared' AND a.include_in_budget = 1""",
                   [tid, scope.space_id, *params]).fetchone()
    if t is None:
        raise PiggyBankError("purchase not found")
    if not isinstance(raw, list) or len(raw) > MAX_PARTS:
        raise PiggyBankError(f"split it into at most {MAX_PARTS} parts")
    clean: dict[str, int] = {}
    if raw:
        if t["amount_minor"] >= 0 or t["is_transfer"]:
            raise PiggyBankError("only a purchase can be split")
        active = {b["id"] for b in _active(db, scope.space_id, (t["budget_date"] or t["date"])[:7])}
        for p in raw:
            pig = p.get("piggy_bank_id") if isinstance(p, dict) else None
            amount = p.get("amount_minor") if isinstance(p, dict) else None
            if pig not in active:
                raise PiggyBankError("each part needs one of that month's piggy banks")
            if pig in clean:
                raise PiggyBankError("each piggy bank can be in the split once")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                raise PiggyBankError("each part needs an amount more than zero")
            clean[pig] = amount
        if len(clean) < 2:
            raise PiggyBankError("a split needs at least two piggy banks")
        if sum(clean.values()) != -t["amount_minor"]:
            raise PiggyBankError("the parts must add up to the purchase")
    with transaction(db):
        db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tid,))
        for pig, amount in clean.items():
            db.execute("INSERT INTO transaction_splits (transaction_id, space_id, piggy_bank_id, amount_minor, "
                       "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (tid, scope.space_id, pig, amount, actor_id, now()))
        audit(db, scope.space_id, actor_id, "purchase_split" if clean else "purchase_unsplit", transaction_id=tid)
    return parts(db, tid)


def move(db: sqlite3.Connection, from_id: str, to_id: str) -> None:
    """A posted purchase takes over its pending one's parts (inside sync's transaction)."""
    db.execute("UPDATE transaction_splits SET transaction_id = ? WHERE transaction_id = ?", (to_id, from_id))


def fit(db: sqlite3.Connection, txn_id: str) -> None:
    """Keep a split adding up to its purchase after the bank changes the amount: the largest part
    takes the difference; if it can't (or it's no longer a purchase), the split ends."""
    rows = db.execute("SELECT piggy_bank_id, amount_minor FROM transaction_splits WHERE transaction_id = ? "
                      "ORDER BY amount_minor DESC, piggy_bank_id", (txn_id,)).fetchall()
    if not rows:
        return
    t = db.execute("SELECT amount_minor, is_transfer FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    diff = -t["amount_minor"] - sum(r["amount_minor"] for r in rows)
    if diff == 0:
        return
    if t["amount_minor"] >= 0 or t["is_transfer"] or rows[0]["amount_minor"] + diff <= 0:
        db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (txn_id,))
        return
    db.execute("UPDATE transaction_splits SET amount_minor = amount_minor + ? WHERE transaction_id = ? "
               "AND piggy_bank_id = ?", (diff, txn_id, rows[0]["piggy_bank_id"]))
