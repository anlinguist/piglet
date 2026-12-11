from __future__ import annotations

from piglet.crypto import CredentialBox, generate_key
from piglet.db import connect, migrate
from piglet.spaces import create_space, create_user
from piglet.providers.base import SyncBatch
from piglet.providers.fake import FakeProvider
from piglet.sync import link_connection
from piglet.worker import SyncWorker

from .conftest import acct

NOW = 1_800_000_000


def setup(tmp_path):
    path = tmp_path / "w.sqlite3"
    db = connect(path)
    migrate(db)
    u = create_user(db, "a@example.com", "A")
    sid = create_space(db, "H", u)
    provider, box = FakeProvider(), CredentialBox(generate_key())
    conns = []
    for _ in range(3):
        cid = link_connection(db, provider, box, sid, u.id, "p")
        provider.queue(list(provider.items)[-1], SyncBatch(accounts=[acct(f"a-{cid}")]))
        conns.append(cid)
    return db, provider, SyncWorker(path, provider, box, poll_interval_hours=24, clock=lambda: NOW), conns


def test_duplicate_requests_collapse(tmp_path):
    db, provider, worker, (c1, c2, _) = setup(tmp_path)
    for reason in ("webhook", "webhook", "manual"):
        worker.enqueue(c1, reason)
    worker.enqueue(c2, "link")
    assert worker.run_pending() == 2
    reasons = [r[0] for r in db.execute("SELECT reason FROM sync_runs ORDER BY started_at, id")]
    assert reasons == ["webhook", "link"]


def test_poll_queues_stale_active_connections_only(tmp_path):
    db, provider, worker, (fresh, stale, waiting) = setup(tmp_path)
    db.execute("UPDATE connections SET last_synced_at = ? WHERE id = ?", (NOW - 3600, fresh))
    db.execute("UPDATE connections SET last_synced_at = ? WHERE id = ?", (NOW - 25 * 3600, stale))
    db.execute("UPDATE connections SET status = 'reauth_required' WHERE id = ?", (waiting,))
    assert worker.queue_due_polls(db) == 1
    worker.run_pending()
    assert [r[0] for r in db.execute("SELECT connection_id FROM sync_runs")] == [stale]


def test_worker_survives_errors(tmp_path):
    db, provider, worker, (c1, c2, _) = setup(tmp_path)
    worker.enqueue("conn_missing", "manual")  # sync_connection raises ValueError
    worker.enqueue(c2, "manual")
    assert worker.run_pending() == 2
    assert db.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1


def test_thread_starts_and_stops(tmp_path):
    db, provider, worker, (c1, _, _) = setup(tmp_path)
    worker.start()
    worker.enqueue(c1, "manual")
    worker.stop(timeout=5)
    assert not worker._thread.is_alive()


def test_a_finished_sync_says_which_space_to_reload(tmp_path):
    db, provider, worker, (c1, _, _) = setup(tmp_path)
    told: list[str] = []
    worker.on_synced = told.append
    worker.enqueue(c1, "manual")
    worker.run_pending()
    assert told == [db.execute("SELECT space_id FROM connections WHERE id = ?", (c1,)).fetchone()[0]]
