-- Automations: something Piglet writes to the log on a schedule ("every Friday, how much we
-- spent eating out"). Members create and remove them by accepting proposals; each runs as a
-- read-only log turn for the audience of the conversation it was made in.

CREATE TABLE automations (
    id                TEXT PRIMARY KEY,
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    audience          TEXT NOT NULL CHECK (audience IN ('shared', 'private')),
    audience_user_id  TEXT REFERENCES users(id),
    title             TEXT NOT NULL,
    instruction       TEXT NOT NULL,
    cadence           TEXT NOT NULL CHECK (cadence IN ('daily', 'weekly', 'monthly')),
    weekday           INTEGER CHECK (weekday BETWEEN 0 AND 6),        -- weekly: 0 = Monday
    day_of_month      INTEGER CHECK (day_of_month BETWEEN 1 AND 28),  -- monthly
    hour              INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23), -- the space's time zone
    created_by        TEXT NOT NULL,   -- no foreign key: a shared automation outlives its creator leaving
    created_at        INTEGER NOT NULL,
    removed_at        INTEGER,
    CHECK ((audience = 'shared' AND audience_user_id IS NULL)
        OR (audience = 'private' AND audience_user_id IS NOT NULL))
) STRICT;
CREATE INDEX automations_space ON automations(space_id) WHERE removed_at IS NULL;

CREATE TABLE proposals_new (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    thread_id     TEXT NOT NULL REFERENCES threads(id),
    message_id    TEXT REFERENCES messages(id),
    kind          TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                'automation', 'remove_automation')),
    payload_json  TEXT NOT NULL,
    summary       TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'declined', 'failed')),
    decided_by    TEXT REFERENCES users(id),
    decided_at    INTEGER,
    result        TEXT,
    created_at    INTEGER NOT NULL
) STRICT;
INSERT INTO proposals_new SELECT * FROM proposals;
DROP TABLE proposals;
ALTER TABLE proposals_new RENAME TO proposals;
CREATE INDEX proposals_thread ON proposals(thread_id, status);
