"""The space log, threads, messages and memory, with audience checks.

Every object here has an audience (``scope.Audience``): the whole space, or one
member. A user can read an object only if they belong to the space and the
audience includes them. Functions that take a ``user_id`` enforce that and raise
``ConversationError`` (safe to show) for anything the user can't see, so a thread id
from another space, or from someone else's private thread, behaves like "not found".

Rules (see docs/plans/data-model.md, "Conversation"):

* A thread's audience is fixed at creation. "Share this" makes a new shared thread.
* A thread opened from a log entry inherits that entry's audience or narrows it, and
  never widens it: a private alert can only start a private thread.
* Creating a thread drops a ``thread_card`` into the log for the same audience.
* Memories are capped per audience (``MAX_MEMORIES`` for the space, and as many for each
  member's private ones), so nobody fills a cap that someone else can't see to clear.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .db import now, transaction
from .spaces import joined_by_invite_at, require_member
from .ids import check_id, new_id
from .scope import Audience

TITLE_MAX = 80
MESSAGE_MAX = 4000
MEMORY_MAX = 500
MAX_MEMORIES = 100


class ConversationError(Exception):
    """Not found or not allowed. The message is safe to show."""


def _aud_cols(aud: Audience) -> tuple[str, str | None]:
    return ("shared", None) if aud.is_shared else ("private", aud.user_id)


def _readable(row: sqlite3.Row | None, user_id: str) -> bool:
    return row is not None and (row["audience"] == "shared" or row["audience_user_id"] == user_id)


# --------------------------------------------------------------------- threads --

def get_thread(db: sqlite3.Connection, thread_id: Any, user_id: str) -> sqlite3.Row:
    try:
        tid = check_id(thread_id, "th")
    except ValueError:
        raise ConversationError("thread not found") from None
    row = db.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
    if row is None or not _readable(row, user_id):
        raise ConversationError("thread not found")
    require_member(db, row["space_id"], user_id)
    return row


def get_log_entry(db: sqlite3.Connection, entry_id: Any, user_id: str) -> sqlite3.Row:
    try:
        eid = check_id(entry_id, "log")
    except ValueError:
        raise ConversationError("log entry not found") from None
    row = db.execute("SELECT * FROM log_entries WHERE id = ?", (eid,)).fetchone()
    if row is None or not _readable(row, user_id):
        raise ConversationError("log entry not found")
    require_member(db, row["space_id"], user_id)
    return row


def create_thread(db: sqlite3.Connection, space_id: str, user_id: str, *, shared: bool,
                  title: str = "", seed_log_entry_id: str | None = None) -> sqlite3.Row:
    require_member(db, space_id, user_id)
    seed = None
    if seed_log_entry_id is not None:
        seed = get_log_entry(db, seed_log_entry_id, user_id)
        if seed["space_id"] != space_id:
            raise ConversationError("log entry not found")
        if seed["audience"] == "private":
            shared = False  # never widen a private entry's audience
    aud = Audience(space_id) if shared else Audience(space_id, user_id)
    audience, audience_user = _aud_cols(aud)
    tid = new_id("th")
    t = now()
    with transaction(db):
        db.execute("INSERT INTO threads (id, space_id, audience, audience_user_id, created_by, title, "
                   "seed_log_entry_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (tid, space_id, audience, audience_user, user_id, title.strip()[:TITLE_MAX],
                    seed["id"] if seed else None, t, t))
        add_log_entry(db, aud, kind="thread_card", author_kind="system", thread_id=tid,
                      payload={"created_by": user_id})
        # The entry links to the first conversation opened from it for exactly its audience: a
        # shared entry never points at someone's private thread.
        if seed is not None and seed["thread_id"] is None and (seed["audience"], seed["audience_user_id"]) == (
                audience, audience_user):
            db.execute("UPDATE log_entries SET thread_id = ? WHERE id = ?", (tid, seed["id"]))
    return db.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()


def list_threads(db: sqlite3.Connection, space_id: str, user_id: str, *,
                 include_archived: bool = False, limit: int = 100) -> list[sqlite3.Row]:
    require_member(db, space_id, user_id)
    return db.execute(
        "SELECT * FROM threads WHERE space_id = ? AND (audience = 'shared' OR audience_user_id = ?) "
        f"{'' if include_archived else 'AND archived = 0'} ORDER BY updated_at DESC, id DESC LIMIT ?",
        (space_id, user_id, max(1, min(limit, 300)))).fetchall()


# What "waiting for a decision" means, for the home screen's count and its attention sheet alike:
# pending, in a conversation this person can read (and so decide: anyone who can read a thread
# can, except a proposal that belongs to one person, like a view change, which only they can),
# not archived, and with a reply to decide it on (one with none has no card; retention.py).
# Parameters: space, space, user, user.
_PENDING = ("p.space_id = ? AND t.space_id = ? AND p.status = 'pending' AND t.archived = 0 "
            "AND p.message_id IS NOT NULL AND (t.audience = 'shared' OR t.audience_user_id = ?) "
            "AND (p.owner_user_id IS NULL OR p.owner_user_id = ?)")


def pending_proposals(db: sqlite3.Connection, space_id: str, user_id: str) -> dict[str, int]:
    """Proposals still waiting for a decision, per thread, that this person can decide."""
    require_member(db, space_id, user_id)
    return {r["thread_id"]: r["n"] for r in db.execute(
        "SELECT p.thread_id, count(*) AS n FROM proposals p JOIN threads t ON t.id = p.thread_id "
        f"WHERE {_PENDING} GROUP BY p.thread_id", (space_id, space_id, user_id, user_id))}


def attention_proposals(db: sqlite3.Connection, space_id: str, user_id: str) -> list[dict[str, Any]]:
    """The same proposals as ``pending_proposals``, one by one and newest first, for the home
    screen's attention sheet: each with its conversation and the card its thread shows (the
    server-written summary, plus the server-built details its message stored)."""
    require_member(db, space_id, user_id)
    rows = db.execute(
        "SELECT p.id, p.summary, p.status, p.decided_by, p.result, p.created_at, p.thread_id, p.owner_user_id, "
        "t.title, t.audience, m.parts_json FROM proposals p JOIN threads t ON t.id = p.thread_id "
        f"JOIN messages m ON m.id = p.message_id WHERE {_PENDING} "
        "ORDER BY p.created_at DESC, p.id DESC", (space_id, space_id, user_id, user_id)).fetchall()
    out = []
    for r in rows:
        part = next((x for x in json.loads(r["parts_json"] or "[]")
                     if x.get("type") == "proposal" and x.get("proposalId") == r["id"]), {})
        card = {"type": "proposal", "proposalId": r["id"], "summary": r["summary"], "status": r["status"],
                "decidedBy": r["decided_by"], "result": r["result"], "forUserId": r["owner_user_id"]}
        if isinstance(part.get("details"), dict):
            card["details"] = part["details"]
        out.append({"threadId": r["thread_id"], "threadTitle": r["title"], "shared": r["audience"] == "shared",
                    "createdAt": r["created_at"], "proposal": card})
    return out


def update_thread(db: sqlite3.Connection, thread_id: Any, user_id: str, *, title: str | None = None,
                  archived: bool | None = None) -> sqlite3.Row:
    row = get_thread(db, thread_id, user_id)
    with transaction(db):
        if title is not None:
            db.execute("UPDATE threads SET title = ? WHERE id = ?", (title.strip()[:TITLE_MAX], row["id"]))
        if archived is not None:
            db.execute("UPDATE threads SET archived = ? WHERE id = ?", (int(archived), row["id"]))
    return db.execute("SELECT * FROM threads WHERE id = ?", (row["id"],)).fetchone()


# -------------------------------------------------------------------- messages --

def add_message(db: sqlite3.Connection, thread: sqlite3.Row, *, author_kind: str,
                author_user_id: str | None = None, text: str = "",
                parts: list[dict[str, Any]] | None = None, in_reply_to: str | None = None,
                with_files: bool = False) -> sqlite3.Row:
    """``with_files``: the caller attaches files to it in the same transaction, so a person's
    message may have no text (attachments.attach)."""
    if author_kind == "user" and not text.strip() and not with_files:
        raise ConversationError("message is empty")
    mid = new_id("msg")
    t = now()
    with transaction(db):
        db.execute("INSERT INTO messages (id, thread_id, author_kind, author_user_id, text, parts_json, "
                   "in_reply_to, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (mid, thread["id"], author_kind, author_user_id, text[:MESSAGE_MAX * 4] if author_kind != "user"
                    else text.strip()[:MESSAGE_MAX], json.dumps(parts) if parts else None, in_reply_to, t))
        db.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (t, thread["id"]))
    return db.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()


def messages(db: sqlite3.Connection, thread_id: str, *, before: str | None = None,
             limit: int = 50, from_start: bool = False) -> list[sqlite3.Row]:
    """Oldest first: the latest ``limit`` (before ``before``), or with ``from_start`` the
    first ``limit``. Callers check access with ``get_thread`` first."""
    limit = max(1, min(limit, 200))
    if from_start:
        return db.execute("SELECT * FROM messages WHERE thread_id = ? ORDER BY id LIMIT ?",
                          (thread_id, limit)).fetchall()
    if before:
        rows = db.execute("SELECT * FROM messages WHERE thread_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                          (thread_id, before, limit)).fetchall()
    else:
        rows = db.execute("SELECT * FROM messages WHERE thread_id = ? ORDER BY id DESC LIMIT ?",
                          (thread_id, limit)).fetchall()
    return list(reversed(rows))


# ------------------------------------------------------------------------- log --

def add_log_entry(db: sqlite3.Connection, audience: Audience, *, kind: str, author_kind: str = "piglet",
                  label: str | None = None, text: str = "", parts: list[dict[str, Any]] | None = None,
                  payload: dict[str, Any] | None = None, thread_id: str | None = None) -> str:
    aud, aud_user = _aud_cols(audience)
    eid = new_id("log")
    with transaction(db):
        db.execute("INSERT INTO log_entries (id, space_id, audience, audience_user_id, kind, label, author_kind, "
                   "text, parts_json, payload_json, thread_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (eid, audience.space_id, aud, aud_user, kind, label, author_kind, text,
                    json.dumps(parts) if parts else None, json.dumps(payload) if payload else None,
                    thread_id, now()))
    return eid


def log(db: sqlite3.Connection, space_id: str, user_id: str, *, before: str | None = None,
        limit: int = 50) -> list[sqlite3.Row]:
    """The space log as this user sees it: space entries plus their own private ones, newest first."""
    require_member(db, space_id, user_id)
    limit = max(1, min(limit, 200))
    sql = ("SELECT * FROM log_entries WHERE space_id = ? AND (audience = 'shared' OR audience_user_id = ?) "
           + ("AND id < ? " if before else "") + "ORDER BY id DESC LIMIT ?")
    params: list[Any] = [space_id, user_id] + ([before] if before else []) + [limit]
    return db.execute(sql, params).fetchall()


LOG_PAGE = 50


def log_page(db: sqlite3.Connection, space_id: str, user_id: str, *,
             before: str | None = None) -> tuple[list[sqlite3.Row], bool, bool]:
    """A page of ``log`` for the app: (entries newest first, whether older ones exist, whether
    any this user can see predate their joining by invite). The app folds those last ones into
    "Earlier in …" for someone who joined a space that already had history; it's only to cut the
    noise, not a visibility rule (they're entries this user may read anyway)."""
    rows = log(db, space_id, user_id, before=before, limit=LOG_PAGE + 1)
    joined = joined_by_invite_at(db, space_id, user_id)
    earlier = joined is not None and db.execute(
        "SELECT 1 FROM log_entries WHERE space_id = ? AND (audience = 'shared' OR audience_user_id = ?) "
        "AND created_at < ? LIMIT 1", (space_id, user_id, joined)).fetchone() is not None
    return rows[:LOG_PAGE], len(rows) > LOG_PAGE, earlier


def mark_read(db: sqlite3.Connection, user_id: str, target: str, last_id: str) -> None:
    with transaction(db):
        db.execute("INSERT INTO read_cursors (user_id, target, last_read_id) VALUES (?, ?, ?) "
                   "ON CONFLICT (user_id, target) DO UPDATE SET last_read_id = max(last_read_id, excluded.last_read_id)",
                   (user_id, target, last_id))


# ---------------------------------------------------------------------- memory --

def memories_for(db: sqlite3.Connection, audience: Audience) -> list[sqlite3.Row]:
    """What Piglet may recall when writing for this audience: space memories, plus the
    member's own private memories when the audience is that member alone."""
    return db.execute(
        "SELECT * FROM memories WHERE space_id = ? AND (audience = 'shared' OR "
        "(audience = 'private' AND audience_user_id = ?)) ORDER BY id LIMIT ?",
        (audience.space_id, audience.user_id, 2 * MAX_MEMORIES)).fetchall()


def remember(db: sqlite3.Connection, audience: Audience, text: str, *,
             source_message_id: str | None = None) -> str:
    text = " ".join(text.split())[:MEMORY_MAX]
    if len(text) < 3:
        raise ConversationError("memory is too short")
    aud, aud_user = _aud_cols(audience)
    count = db.execute("SELECT count(*) FROM memories WHERE space_id = ? AND audience = ? AND audience_user_id IS ?",
                       (audience.space_id, aud, aud_user)).fetchone()[0]
    if count >= MAX_MEMORIES:
        raise ConversationError("memory is full; forget something first")
    mid = new_id("mem")
    with transaction(db):
        db.execute("INSERT INTO memories (id, space_id, audience, audience_user_id, text, source_message_id, "
                   "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (mid, audience.space_id, aud, aud_user, text, source_message_id, now(), now()))
    return mid


def forget(db: sqlite3.Connection, memory_id: Any, user_id: str) -> None:
    try:
        mid = check_id(memory_id, "mem")
    except ValueError:
        raise ConversationError("memory not found") from None
    row = db.execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone()
    if row is None or not _readable(row, user_id):
        raise ConversationError("memory not found")
    require_member(db, row["space_id"], user_id)
    with transaction(db):
        db.execute("DELETE FROM memories WHERE id = ?", (mid,))
