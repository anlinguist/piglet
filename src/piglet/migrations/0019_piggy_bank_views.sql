-- How each person views the piggy banks (piggy_views.py). The budget stays shared; a view only
-- changes how one person's app shows it: by month (the default), by week, or by pay period.
-- piggy_bank_id '' is that person's default for piggy banks without a setting of their own.
-- No foreign key on piggy_bank_id (the '' default can't have one): a view of a piggy bank that's
-- removed is ignored, and deleting the space deletes these rows (purge.py).
CREATE TABLE piggy_bank_views (
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    user_id        TEXT NOT NULL REFERENCES users(id),
    piggy_bank_id  TEXT NOT NULL,                 -- a pig_ id, or '' for this person's default
    lens           TEXT NOT NULL CHECK (lens IN ('month', 'week', 'pay_period')),
    updated_at     INTEGER NOT NULL,
    PRIMARY KEY (space_id, user_id, piggy_bank_id)
) STRICT;

-- A person's pay schedule, for the pay period view. Per person rather than per space, since
-- paydays don't depend on the space. anchor is one payday (YYYY-MM-DD); weekly and biweekly
-- repeat from it, monthly is anchor's day of the month, and semimonthly is anchor's day and
-- second_day (a day past the end of a short month means its last day).
CREATE TABLE pay_schedules (
    user_id     TEXT PRIMARY KEY REFERENCES users(id),
    cadence     TEXT NOT NULL CHECK (cadence IN ('weekly', 'biweekly', 'semimonthly', 'monthly')),
    anchor      TEXT NOT NULL,
    second_day  INTEGER CHECK (second_day BETWEEN 1 AND 31),
    updated_at  INTEGER NOT NULL,
    CHECK ((cadence = 'semimonthly') = (second_day IS NOT NULL))
) STRICT;

-- A proposal can belong to one person (owner_user_id): a view proposal is theirs alone to accept
-- or decline, in whatever conversation it was made. NULL: anyone who can read the thread decides.
CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view')),
    payload_json   TEXT NOT NULL,
    summary        TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'declined', 'failed')),
    decided_by     TEXT REFERENCES users(id),
    decided_at     INTEGER,
    result         TEXT,
    created_at     INTEGER NOT NULL,
    owner_user_id  TEXT REFERENCES users(id),
    CHECK (kind != 'my_view' OR owner_user_id IS NOT NULL)
) STRICT;
INSERT INTO proposals_new (id, space_id, thread_id, message_id, kind, payload_json, summary, status, decided_by,
                           decided_at, result, created_at)
SELECT id, space_id, thread_id, message_id, kind, payload_json, summary, status, decided_by, decided_at, result,
       created_at FROM proposals;
DROP TABLE proposals;
ALTER TABLE proposals_new RENAME TO proposals;
CREATE INDEX proposals_thread ON proposals(thread_id, status);
