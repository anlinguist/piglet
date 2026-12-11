"""Visibility: what the agent may see is decided by who can read the output.

Every thread, log entry and memory has an ``Audience``: the whole space, or one
member privately. ``scope_for`` turns an audience into a ``Scope``, the frozen set
of account ids the work may read. Every query in ``queries`` takes a ``Scope`` and
filters on it in SQL; nothing else decides visibility.

    space audience     -> accounts with visibility = 'shared'
    private audience for U -> space accounts + U's private accounts

Hidden accounts are excluded everywhere. Scopes are built per turn from server-side
state (the thread row, the session's user), never from tool arguments.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from .spaces import require_member


@dataclass(frozen=True)
class Audience:
    space_id: str
    user_id: str | None = None  # None = every member of the space

    @property
    def is_shared(self) -> bool:
        return self.user_id is None

    @classmethod
    def of_row(cls, row: sqlite3.Row) -> Audience:
        """From a threads / log_entries / memories row."""
        if row["audience"] == "shared":
            return cls(row["space_id"])
        return cls(row["space_id"], row["audience_user_id"])

    def can_read(self, space_id: str, user_id: str) -> bool:
        """Whether ``user_id`` (already known to be a member) may read output for this audience."""
        return space_id == self.space_id and (self.user_id is None or self.user_id == user_id)


@dataclass(frozen=True)
class Scope:
    audience: Audience
    account_ids: frozenset[str]

    @property
    def space_id(self) -> str:
        return self.audience.space_id

    def sql(self, column: str = "account_id") -> tuple[str, list[str]]:
        """A ``WHERE`` fragment restricting ``column`` to this scope, plus its parameter."""
        return f"{column} IN (SELECT value FROM json_each(?))", [json.dumps(sorted(self.account_ids))]

    def allows(self, account_id: str) -> bool:
        return account_id in self.account_ids


def scope_for(db: sqlite3.Connection, audience: Audience) -> Scope:
    if audience.user_id is not None:
        require_member(db, audience.space_id, audience.user_id)
    rows = db.execute(
        "SELECT id FROM accounts WHERE space_id = ? AND hidden = 0 AND "
        "(visibility = 'shared' OR (visibility = 'private' AND visibility_owner_id = ?))",
        (audience.space_id, audience.user_id),
    )
    return Scope(audience, frozenset(r["id"] for r in rows))
