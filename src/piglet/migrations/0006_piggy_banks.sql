-- Piggy banks (piggy_banks.py) replace per-category budgets. A piggy bank has a monthly amount
-- (versioned like budgets were), the categories that feed it, and a rule for what happens to
-- money left at the end of a month. Moves shift money between piggy banks for one month.

CREATE TABLE piggy_banks (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    name           TEXT NOT NULL,
    emoji          TEXT,
    position       INTEGER NOT NULL DEFAULT 0,
    leftover       TEXT NOT NULL DEFAULT 'reset' CHECK (leftover IN ('reset', 'rollover', 'put_toward')),
    leftover_to    TEXT,              -- put_toward: where it goes, in the space's words ("Credit card debt")
    removed_from   TEXT,              -- 'YYYY-MM': gone from this month on (earlier months keep it)
    created_by     TEXT NOT NULL REFERENCES users(id),
    created_at     INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX piggy_banks_name ON piggy_banks(space_id, name COLLATE NOCASE) WHERE removed_from IS NULL;

CREATE TABLE piggy_bank_amounts (
    piggy_bank_id   TEXT NOT NULL REFERENCES piggy_banks(id),
    space_id        TEXT NOT NULL REFERENCES spaces(id),
    effective_from  TEXT NOT NULL,    -- 'YYYY-MM': applies from this month until superseded
    amount_minor    INTEGER NOT NULL CHECK (amount_minor >= 0),
    created_by      TEXT NOT NULL REFERENCES users(id),
    created_at      INTEGER NOT NULL,
    PRIMARY KEY (piggy_bank_id, effective_from)
) STRICT;

-- A category feeds at most one piggy bank. A removed piggy bank keeps its categories (so its
-- past months still add up) until another piggy bank takes them.
CREATE TABLE piggy_bank_categories (
    category_id    TEXT PRIMARY KEY REFERENCES categories(id),
    piggy_bank_id  TEXT NOT NULL REFERENCES piggy_banks(id),
    space_id       TEXT NOT NULL REFERENCES spaces(id)
) STRICT;
CREATE INDEX piggy_bank_categories_bank ON piggy_bank_categories(piggy_bank_id);

CREATE TABLE piggy_bank_moves (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    month          TEXT NOT NULL,     -- 'YYYY-MM': the move applies to this month only
    from_id        TEXT NOT NULL REFERENCES piggy_banks(id),
    to_id          TEXT NOT NULL REFERENCES piggy_banks(id),
    amount_minor   INTEGER NOT NULL CHECK (amount_minor > 0),
    created_by     TEXT NOT NULL REFERENCES users(id),
    created_at     INTEGER NOT NULL
) STRICT;
CREATE INDEX piggy_bank_moves_month ON piggy_bank_moves(space_id, month);

-- A purchase someone left out of piggy banks (a work expense that gets reimbursed, say).
ALTER TABLE transactions ADD COLUMN budget_excluded INTEGER NOT NULL DEFAULT 0;

-- Each budgeted category becomes a piggy bank of the same name, with its history.
INSERT INTO piggy_banks (id, space_id, name, created_by, created_at)
SELECT 'pig_' || substr(b.id, 5), b.space_id, c.name, b.created_by, b.created_at
FROM budgets b JOIN categories c ON c.id = b.category_id
WHERE b.id = (SELECT b2.id FROM budgets b2 WHERE b2.space_id = b.space_id AND b2.category_id = b.category_id
              ORDER BY b2.effective_from, b2.id LIMIT 1);
INSERT INTO piggy_bank_categories (category_id, piggy_bank_id, space_id)
SELECT b.category_id, 'pig_' || substr(b.id, 5), b.space_id FROM budgets b
WHERE 'pig_' || substr(b.id, 5) IN (SELECT id FROM piggy_banks);
INSERT INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, amount_minor, created_by, created_at)
SELECT pc.piggy_bank_id, b.space_id, b.effective_from, b.amount_minor, b.created_by, b.created_at
FROM budgets b JOIN piggy_bank_categories pc ON pc.category_id = b.category_id;
DROP TABLE budgets;

-- Proposals gain the piggy bank kinds ('set_budget' stays for old rows; it can't be accepted now).
CREATE TABLE proposals_new (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    thread_id     TEXT NOT NULL REFERENCES threads(id),
    message_id    TEXT REFERENCES messages(id),
    kind          TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                'piggy_banks', 'piggy_move', 'remove_piggy_bank')),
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
