"""One background thread that runs every sync, so a connection never syncs twice at once.

Requests come from webhooks, new links and reconnects. Queued requests for
the same connection collapse into one. The safety-net poll queues any active
connection not synced within ``poll_interval_hours``, so webhooks are an optimization,
not a dependency. Connections waiting on the user (``reauth_required``) or disconnected
are skipped by the poll; a webhook or reconnect re-queues them. One that only needs
reconnecting *soon* (``sync.RECONNECT_SOON``) still works, so it's polled as usual.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .crypto import CredentialBox
from .db import connect
from .logs import log_event
from .providers.base import BankProvider
from .sync import RECONNECT_SOON, sync_connection

logger = logging.getLogger(__name__)

TICK_SECONDS = 60


class SyncWorker:
    def __init__(self, db_path: str | Path, provider: BankProvider, box: CredentialBox, *,
                 poll_interval_hours: int = 24, clock: Callable[[], float] = time.time) -> None:
        self._db_path = db_path
        self._provider = provider
        self._box = box
        self._poll_seconds = poll_interval_hours * 3600
        self._clock = clock
        self._cond = threading.Condition()
        self._queue: dict[str, str] = {}  # connection_id -> reason (insertion-ordered)
        self._stop = False
        self._thread: threading.Thread | None = None
        self._last_poll = 0.0
        # Called with a space's id after one of its banks synced (from this worker's thread): the
        # server tells open apps to reload, thread-safely.
        self.on_synced: Callable[[str], None] | None = None

    def enqueue(self, connection_id: str, reason: str) -> None:
        with self._cond:
            self._queue.setdefault(connection_id, reason)
            self._cond.notify()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="piglet-sync", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify()
        if self._thread:
            self._thread.join(timeout)

    def run_pending(self) -> int:
        """Drain the queue on the calling thread (tests and the CLI)."""
        db = connect(self._db_path)
        try:
            return self._drain(db)
        finally:
            db.close()

    def queue_due_polls(self, db) -> int:
        cutoff = int(self._clock() - self._poll_seconds)
        rows = db.execute("SELECT id FROM connections WHERE (status IN ('ok', 'error') OR status_detail = ?) "
                          "AND provider != 'demo' "  # demo spaces' made-up banks never sync
                          "AND (last_synced_at IS NULL OR last_synced_at < ?)", (RECONNECT_SOON, cutoff)).fetchall()
        for r in rows:
            self.enqueue(r["id"], "poll")
        return len(rows)

    def _drain(self, db) -> int:
        done = 0
        while True:
            with self._cond:
                if not self._queue or self._stop:
                    return done
                cid = next(iter(self._queue))
                reason = self._queue.pop(cid)
            try:
                sync_connection(db, self._provider, self._box, cid, reason=reason)
            except Exception as e:  # keep the worker alive; sync_connection records provider errors itself
                log_event(logger, logging.ERROR, "sync_worker_error", connection_id=cid, exc=type(e).__name__)
            done += 1
            if self.on_synced is not None:
                row = db.execute("SELECT space_id FROM connections WHERE id = ?", (cid,)).fetchone()
                if row is not None:
                    try:
                        self.on_synced(row["space_id"])
                    except Exception as e:
                        log_event(logger, logging.ERROR, "sync_notify_error", exc=type(e).__name__)

    def _run(self) -> None:
        db = connect(self._db_path)
        try:
            while True:
                with self._cond:
                    if self._stop:
                        return
                    if not self._queue:
                        self._cond.wait(TICK_SECONDS)
                    if self._stop:
                        return
                if self._clock() - self._last_poll >= TICK_SECONDS:
                    self._last_poll = self._clock()
                    try:
                        self.queue_due_polls(db)
                    except Exception as e:
                        log_event(logger, logging.ERROR, "sync_poll_error", exc=type(e).__name__)
                self._drain(db)
        finally:
            db.close()
