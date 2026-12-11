"""JSON shapes for the app API (threads, messages, log entries)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .attachments import meta_view


def _json(raw: str | None) -> Any:
    return json.loads(raw) if raw else None


def thread_view(row: sqlite3.Row | dict[str, Any], active_turn: str | None = None,
                pending: int = 0) -> dict[str, Any]:
    """``pending``: proposals in it still waiting for a decision (the thread list only)."""
    return {"id": row["id"], "shared": row["audience"] == "shared", "title": row["title"],
            "createdBy": row["created_by"], "archived": bool(row["archived"]),
            "seedLogEntryId": row["seed_log_entry_id"], "createdAt": row["created_at"],
            "updatedAt": row["updated_at"], "activeTurnId": active_turn,
            "pendingProposals": pending}


def message_view(row: sqlite3.Row | dict[str, Any], proposals: dict[str, sqlite3.Row] | None = None,
                 files: dict[str, list[sqlite3.Row]] | None = None) -> dict[str, Any]:
    """``files``: attachment rows per message id (attachments.for_messages)."""
    parts = _json(row["parts_json"]) or []
    if proposals:
        for p in parts:  # proposal cards show their current state, not the state when written
            if p.get("type") == "proposal" and p.get("proposalId") in proposals:
                pr = proposals[p["proposalId"]]
                p.update(status=pr["status"], decidedBy=pr["decided_by"], result=pr["result"],
                         forUserId=pr["owner_user_id"])  # only that person can decide it (a view change)
    return {"id": row["id"], "threadId": row["thread_id"], "authorKind": row["author_kind"],
            "authorUserId": row["author_user_id"], "text": row["text"], "parts": parts,
            "inReplyTo": row["in_reply_to"], "createdAt": row["created_at"],
            "attachments": [meta_view(f) for f in (files or {}).get(row["id"], [])]}


def entry_view(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "shared": row["audience"] == "shared", "kind": row["kind"],
            "label": row["label"], "authorKind": row["author_kind"], "text": row["text"],
            "parts": _json(row["parts_json"]), "payload": _json(row["payload_json"]),
            "threadId": row["thread_id"], "createdAt": row["created_at"]}


def proposals_for(db: sqlite3.Connection, message_rows: list[sqlite3.Row]) -> dict[str, sqlite3.Row]:
    ids = [r["id"] for r in message_rows]
    if not ids:
        return {}
    rows = db.execute("SELECT * FROM proposals WHERE message_id IN (SELECT value FROM json_each(?))",
                      (json.dumps(ids),)).fetchall()
    return {r["id"]: r for r in rows}
