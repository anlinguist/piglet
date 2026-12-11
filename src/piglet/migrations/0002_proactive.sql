-- Milestone 5: Web Push and proactive summaries and alerts.

CREATE TABLE push_subscriptions (
    endpoint    TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id),
    p256dh      TEXT NOT NULL,
    auth        TEXT NOT NULL,
    created_at  INTEGER NOT NULL
) STRICT;
CREATE INDEX push_subscriptions_user ON push_subscriptions(user_id);

-- At-most-once delivery: a job claims its key (e.g. 'weekly:2026-10-18',
-- 'budget:2026-10:cat_…:80', 'large:txn_…', 'reconnect:conn_…') before writing anything.
CREATE TABLE alerts_sent (
    space_id    TEXT NOT NULL REFERENCES spaces(id),
    key         TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (space_id, key)
) STRICT;

-- Money out of at least this much (minor units) on a single transaction is a "large" alert.
ALTER TABLE spaces ADD COLUMN large_txn_minor INTEGER NOT NULL DEFAULT 50000;
