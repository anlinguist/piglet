-- piglet: foreign_keys off
-- Expected money (expected.py): what people tell Piglet will change, so the forecast counts it. A
-- 'paycheck' row changes a detected paycheck's amount (by its source_key) from starts until ends
-- (Social Security maxed out, a new W-4); a 'one_time' row is money on a day (a commission, a tax
-- refund; negative for a bill). Each has an audience like a memory: shared, or one person's own.
-- Members add and remove them by accepting proposals, so proposals gain two kinds.
CREATE TABLE expected_money (
    id                TEXT PRIMARY KEY,
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    audience          TEXT NOT NULL CHECK (audience IN ('shared', 'private')),
    audience_user_id  TEXT REFERENCES users(id),
    kind              TEXT NOT NULL CHECK (kind IN ('paycheck', 'one_time')),
    label             TEXT NOT NULL,
    source_key        TEXT,
    amount_minor      INTEGER NOT NULL,
    starts            TEXT NOT NULL,
    ends              TEXT,
    created_by        TEXT NOT NULL REFERENCES users(id),
    created_at        INTEGER NOT NULL,
    removed_at        INTEGER,
    CHECK ((audience = 'private') = (audience_user_id IS NOT NULL)),
    CHECK (kind = 'one_time' OR (source_key IS NOT NULL AND amount_minor > 0))
) STRICT;
CREATE INDEX expected_money_space ON expected_money(space_id, removed_at);

CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view',
                                                 'goal', 'remove_goal', 'adjustments', 'funding_order',
                                                 'expected_money', 'remove_expected_money')),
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
INSERT INTO proposals_new SELECT * FROM proposals;
DROP TABLE proposals;
ALTER TABLE proposals_new RENAME TO proposals;
CREATE INDEX proposals_thread ON proposals(thread_id, status);
