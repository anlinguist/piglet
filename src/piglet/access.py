"""The operator's access list: who may sign in, and who may create real spaces.

Two sources, both operator-controlled: ``ALLOWED_EMAILS`` in the environment (exact emails, or
``*`` for anyone) and the ``access_grants`` table, managed on the server with
``piglet-admin access add | remove | list``. A grant is one email at one level:

* ``full``: may sign in and create real spaces, like ``ALLOWED_EMAILS``.
* ``demo``: may sign in to use the demo, but not create a real space.

Who else gets in (people in a space, people with a live invite) and how ``DEMO_ENABLED`` (the
demo mode: ``open``, ``list`` or ``off``) combines with this list is in ``spaces.may_use_app``.
Nothing here is shown to the person: the app only learns ``can_create_space`` and whether the
demo is open to them.

A grant is an operator record: kept until the operator removes it, and deleted when that person
deletes their account (``purge.delete_account``; RETENTION.md). Removing one takes effect on the
person's next request, since every request rechecks ``may_use_app``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .db import now, transaction

LEVELS = ("demo", "full")
NOTE_MAX = 200


def normalize(email: str) -> str:
    email = email.strip().lower()
    if "@" not in email or len(email) > 254 or any(c.isspace() for c in email):
        raise ValueError(f"invalid email: {email!r}")
    return email


def email_allowed(email: str, allowed: frozenset[str]) -> bool:
    """The environment allowlist (``ALLOWED_EMAILS``): exact emails, or ``*`` for anyone."""
    return "*" in allowed or email.strip().lower() in allowed


def level(db: sqlite3.Connection, email: str, allowed: frozenset[str]) -> str | None:
    """'full' (ALLOWED_EMAILS or a full grant), 'demo' (a demo grant), or None."""
    if email_allowed(email, allowed):
        return "full"
    row = db.execute("SELECT level FROM access_grants WHERE email = ?", (email.strip().lower(),)).fetchone()
    return row["level"] if row else None


def grant(db: sqlite3.Connection, email: str, lvl: str = "full", note: str | None = None) -> bool:
    """Add or update a grant (re-adding changes the level, the note and when it was granted).
    True if it was new."""
    if lvl not in LEVELS:
        raise ValueError("level must be 'demo' or 'full'")
    email = normalize(email)
    note = " ".join((note or "").split())[:NOTE_MAX] or None
    with transaction(db):
        new = db.execute("SELECT 1 FROM access_grants WHERE email = ?", (email,)).fetchone() is None
        db.execute("INSERT INTO access_grants (email, level, granted_at, note) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT (email) DO UPDATE SET level = excluded.level, note = excluded.note, "
                   "granted_at = excluded.granted_at", (email, lvl, now(), note))
    return new


def revoke(db: sqlite3.Connection, email: str) -> bool:
    """Remove a grant. True if there was one."""
    with transaction(db):
        return db.execute("DELETE FROM access_grants WHERE email = ?", (normalize(email),)).rowcount > 0


def grants(db: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute("SELECT email, level, granted_at, note FROM access_grants ORDER BY email")]
