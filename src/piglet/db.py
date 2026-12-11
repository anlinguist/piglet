"""SQLite access: one file, WAL mode, plain SQL migrations.

Use ``connect(path)`` once per thread. ``transaction(db)`` wraps a unit of work in
BEGIN IMMEDIATE so writers serialize cleanly instead of failing mid-way.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

MIGRATIONS_PACKAGE = "piglet.migrations"


def connect(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        p = Path(path)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not p.exists():
            # Create 0600 before SQLite opens it.
            os.close(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")
    db.execute("PRAGMA secure_delete = ON")  # deleted rows are overwritten, not left in free pages (RETENTION.md)
    if str(path) != ":memory:":
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
    return db


@contextlib.contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    if db.in_transaction:  # nested: join the outer unit of work
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _migrations() -> list[tuple[int, str, str]]:
    out = []
    for entry in resources.files(MIGRATIONS_PACKAGE).iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            out.append((int(name[:4]), name, entry.read_text("utf-8")))
    return sorted(out)


FK_OFF = "-- piglet: foreign_keys off"


def migrate(db: sqlite3.Connection) -> list[str]:
    """Apply pending migrations in order; returns the names applied.

    A migration whose first line is ``FK_OFF`` (one that rebuilds a table other tables point
    at, SQLite's documented way to change a constraint) runs with foreign keys off, and is
    committed only if ``PRAGMA foreign_key_check`` then finds nothing."""
    db.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
               "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL) STRICT")
    done = {r[0] for r in db.execute("SELECT version FROM schema_migrations")}
    applied = []
    for version, name, sql in _migrations():
        if version in done:
            continue
        fk_off = sql.startswith(FK_OFF)
        if fk_off:
            db.execute("PRAGMA foreign_keys = OFF")  # a no-op inside a transaction, so before BEGIN
        # executescript commits first, so wrap the script and the bookkeeping row together.
        try:
            db.executescript(
                "BEGIN IMMEDIATE;\n" + sql +
                f"\nINSERT INTO schema_migrations VALUES ({version}, '{name}', {int(time.time())});\n"
            )
            if fk_off and db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError(f"{name} left rows pointing at nothing")
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            if fk_off:
                db.execute("PRAGMA foreign_keys = ON")
        applied.append(name)
    return applied


def now() -> int:
    return int(time.time())
