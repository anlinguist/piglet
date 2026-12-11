-- piglet: foreign_keys off
-- Goals are piggy banks of another kind (goals.py): `save` (money going into one account, a
-- dedicated savings account) and `pay_down` (a card or loan's balance brought down to a target).
-- Both are measured from the account's balance (balance_snapshots), never from spending, so the
-- budget's months, sorting, moves, leftovers and recaps leave them out (piggy_banks._active reads
-- only `spend`).
--
-- * kind: 'spend' (every piggy bank so far) | 'save' | 'pay_down'.
-- * audience_user_id: NULL = the space's (a goal on a shared account); a user id = private to that
--   person (a goal on their private account, set up in their private conversation). A goal is
--   shown to an audience only when its account is in that audience's scope too (goals.visible),
--   so it follows its account's visibility on every read.
-- * account_id: the account it's measured on.
-- * start_balance_minor / start_date: the account's balance when the goal began (pay_down: what
--   was owed; save: what was there). count_existing (save): 1 counts the money already there.
-- * piggy_bank_amounts.target_minor / target_date: the goal (save: the amount to save; pay_down:
--   the balance to bring it down to), versioned by effective_from like a spending amount, so a
--   change applies from now on.
ALTER TABLE piggy_banks ADD COLUMN kind TEXT NOT NULL DEFAULT 'spend' CHECK (kind IN ('spend', 'save', 'pay_down'));
ALTER TABLE piggy_banks ADD COLUMN audience_user_id TEXT REFERENCES users(id);
ALTER TABLE piggy_banks ADD COLUMN account_id TEXT REFERENCES accounts(id);
ALTER TABLE piggy_banks ADD COLUMN start_balance_minor INTEGER;
ALTER TABLE piggy_banks ADD COLUMN start_date TEXT;
ALTER TABLE piggy_banks ADD COLUMN count_existing INTEGER NOT NULL DEFAULT 0 CHECK (count_existing IN (0, 1));
CREATE INDEX piggy_banks_account ON piggy_banks(account_id) WHERE account_id IS NOT NULL;

ALTER TABLE piggy_bank_amounts ADD COLUMN target_minor INTEGER CHECK (target_minor IS NULL OR target_minor >= 0);
ALTER TABLE piggy_bank_amounts ADD COLUMN target_date TEXT;

-- Names are unique per audience: the space's piggy banks and goals share one namespace, and a
-- private goal's name never clashes with (or reveals itself to) anyone else's.
DROP INDEX piggy_banks_name;
CREATE UNIQUE INDEX piggy_banks_name ON piggy_banks(space_id, COALESCE(audience_user_id, ''), name COLLATE NOCASE)
    WHERE removed_from IS NULL;

-- The unused goals table from 0001 folds into piggy banks.
DROP TABLE goals;

-- Proposals gain 'goal' (create or change one) and 'remove_goal'.
CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view',
                                                 'goal', 'remove_goal')),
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
