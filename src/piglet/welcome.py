"""The welcome note for someone who joins a space by accepting an invite.

One log entry (``kind = 'piglet_note'``, ``label = 'welcome'``), private to the person who
joined, written by the server from database values (never by the model): who else is in the
space, how many accounts are shared there, and its piggy banks. For example:

    You joined **The Riveras** with Alex and Sam. 4 accounts are shared here. Banks you
    connect are shared with everyone here too, unless you make them private.

    Piggy banks: Groceries, Eating out and Fun money.

The account count is the space audience's scope (shared, not hidden): only what everyone in
the space can see, never anyone's private accounts. ``spaces.accept_invite`` writes it in the
same transaction as the membership, so it's at most once per membership. Leaving deletes it with
the person's other private entries, so someone who leaves and is invited back gets a new one
for the new membership. Nobody gets one for a space they made, or in a demo (nobody is invited
to a demo).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from . import conversation, piggy_banks, queries
from .scope import Audience, scope_for

LABEL = "welcome"


def _md(text: str) -> str:
    """A name as literal Markdown text (the log renders entries as Markdown)."""
    return re.sub(r"([\\`*_{}\[\]<>()#+!|~])", r"\\\1", text)


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def text(db: sqlite3.Connection, space_id: str, user_id: str) -> str:
    sp = db.execute("SELECT name, timezone FROM spaces WHERE id = ?", (space_id,)).fetchone()
    others = [_md(r["display_name"]) for r in db.execute(
        "SELECT u.display_name FROM memberships m JOIN users u ON u.id = m.user_id "
        "WHERE m.space_id = ? AND m.user_id != ? AND u.stand_in = 0 AND u.deleted_at IS NULL "
        "ORDER BY m.joined_at, u.id", (space_id, user_id))]
    scope = scope_for(db, Audience(space_id))  # the whole space's view: shared accounts only
    shared = len(queries.accounts(db, scope))
    month = datetime.now(ZoneInfo(sp["timezone"])).strftime("%Y-%m")
    pigs = [_md(p["name"]) for p in piggy_banks.status(db, scope, month)["piggy_banks"]]

    joined = f"You joined **{_md(sp['name'])}**" + (f" with {_and(others)}." if others else ".")
    accounts = ("No accounts are shared here yet." if shared == 0
                else "1 account is shared here." if shared == 1 else f"{shared} accounts are shared here.")
    banks = (f"Banks you connect are shared with everyone here{' too' if shared else ''}, "
             "unless you make them private.")
    budget = f"Piggy banks: {_and(pigs)}." if pigs else "There are no piggy banks yet. Piglet can help set some up."
    return f"{joined} {accounts} {banks}\n\n{budget}"


def write(db: sqlite3.Connection, space_id: str, user_id: str) -> str:
    """The note, private to ``user_id`` (call inside the transaction that adds the membership)."""
    return conversation.add_log_entry(db, Audience(space_id, user_id), kind="piglet_note", author_kind="system",
                                      label=LABEL, text=text(db, space_id, user_id))
