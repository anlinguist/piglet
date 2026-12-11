"""Writes to the planning layer: categories on transactions and rules. Piggy banks (the
budget) are ``piggy_banks.py``.

Every write names the acting user and is checked against a ``Scope``: you can only
recategorize transactions you can see. Changes to space objects (rules) are
audited. Proposal cards for agent-initiated writes are built on top of these
functions in the agent layer; these are the "accepted" paths.
"""

from __future__ import annotations

import sqlite3

from .db import now, transaction
from .spaces import AccessError, audit, require_member
from .ids import new_id
from .scope import Scope
from .sync import STICKY_SOURCES


def _category(db: sqlite3.Connection, space_id: str, category_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM categories WHERE id = ? AND space_id = ? AND archived = 0",
                     (category_id, space_id)).fetchone()
    if row is None:
        raise AccessError("category not found")
    return row


def set_category(db: sqlite3.Connection, scope: Scope, actor_id: str, txn_ids: list[str],
                 category_id: str, *, source: str = "user") -> int:
    if source not in STICKY_SOURCES:
        raise ValueError("source must be 'user' or 'agent'")
    require_member(db, scope.space_id, actor_id)
    _category(db, scope.space_id, category_id)
    where, params = scope.sql("account_id")
    with transaction(db):
        n = 0
        for tid in dict.fromkeys(txn_ids):
            cur = db.execute(f"UPDATE transactions SET category_id = ?, category_source = ?, updated_at = ? "
                             f"WHERE id = ? AND removed_at IS NULL AND {where}",
                             [category_id, source, now(), tid, *params])
            n += cur.rowcount
        audit(db, scope.space_id, actor_id, "transactions_recategorized", count=n, category_id=category_id)
    return n


def add_rule(db: sqlite3.Connection, space_id: str, actor_id: str, *, match_kind: str,
             match_value: str, category_id: str) -> str:
    if match_kind not in ("merchant", "description_contains"):
        raise ValueError("match_kind must be 'merchant' or 'description_contains'")
    match_value = match_value.strip()
    if len(match_value) < 2:
        raise ValueError("match_value is too short")
    require_member(db, space_id, actor_id)
    _category(db, space_id, category_id)
    rid = new_id("rule")
    with transaction(db):
        db.execute("INSERT INTO categorization_rules (id, space_id, match_kind, match_value, category_id, "
                   "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (rid, space_id, match_kind, match_value, category_id, actor_id, now()))
        audit(db, space_id, actor_id, "rule_added", rule_id=rid)
    return rid

