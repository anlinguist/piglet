"""Housekeeping: operational records are deleted once they pass their retention period
(RETENTION.md). Space data (banks, conversations, budgets) isn't on a timer: it goes when a
bank is disconnected, someone leaves, a space is deleted or an account is deleted (purge.py).
Unsent uploads are on a short timer too (``attachments.ORPHAN_SECONDS``).
The exception is demo spaces (demo.py), made-up data that nobody needs kept: one its owner
hasn't used for ``demo.INACTIVE_DAYS`` is deleted, with its stand-in partner.

Runs from the proactive loop about once an hour; each rule is idempotent.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from . import attachments, demo, purge
from .db import transaction
from .logs import log_event

logger = logging.getLogger(__name__)

DAY = 86400
OPERATIONAL_DAYS = 90   # webhook records, sync history, usage counters, dead invites
ORPHAN_PROPOSAL_SECONDS = 3600  # a proposal whose turn never saved its reply


def sweep(db: sqlite3.Connection, at: float) -> dict[str, int]:
    now = int(at)
    cutoff = now - OPERATIONAL_DAYS * DAY
    cutoff_day = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=OPERATIONAL_DAYS)).strftime("%Y-%m-%d")
    rules = {
        "web_sessions": ("DELETE FROM web_sessions WHERE expires_at <= ?", (now,)),
        "webhook_events": ("DELETE FROM webhook_events WHERE received_at < ?", (cutoff,)),
        "sync_runs": ("DELETE FROM sync_runs WHERE started_at < ?", (cutoff,)),
        "usage_daily": ("DELETE FROM usage_daily WHERE day < ?", (cutoff_day,)),
        # Plaid's public webhook keys, once Plaid has said they expired (webhooks.py).
        "webhook_keys": ("DELETE FROM webhook_keys WHERE expired_at IS NOT NULL AND expired_at < ?", (cutoff,)),
        # Invites never accepted (expired, declined or revoked) hold an outsider's email address.
        "invites": ("DELETE FROM invites WHERE accepted_at IS NULL AND expires_at < ?", (cutoff,)),
        # A proposal is linked to Piglet's reply when the turn finishes (agent._save). One whose
        # turn never finished (the server restarted mid-reply) has no card anywhere, so nobody
        # can decide it: after an hour it's marked failed rather than left waiting forever.
        # A file uploaded in the composer but never sent (attachments.py): only its uploader could
        # ever open it, and they've moved on. Its file goes in the prune below.
        "unsent_attachments": ("DELETE FROM attachments WHERE message_id IS NULL AND created_at < ?",
                               (now - attachments.ORPHAN_SECONDS,)),
        "orphan_proposals": ("UPDATE proposals SET status = 'failed', result = 'its reply was never saved' "
                             "WHERE status = 'pending' AND message_id IS NULL AND created_at < ?",
                             (now - ORPHAN_PROPOSAL_SECONDS,)),
    }
    counts: dict[str, int] = {}
    with transaction(db):
        for name, (sql, args) in rules.items():
            counts[name] = db.execute(sql, args).rowcount
    counts["demo_spaces"] = 0
    for space_id, _owner in demo.stale(db, now):
        purge.delete_demo(db, space_id, reason="inactive")
        counts["demo_spaces"] += 1
    # Files on disk that no row points at (unsent uploads above, or anything a crash left behind).
    counts["attachment_files"] = attachments.prune(db)
    if any(counts.values()):
        log_event(logger, logging.INFO, "retention_sweep", **counts)
    return counts
