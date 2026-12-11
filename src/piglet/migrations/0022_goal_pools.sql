-- piglet: foreign_keys off
-- Savings goals that draw from a pool (goals.py): a `save` goal with account_id NULL holds money
-- "set aside" from the combined balance of a pool of checking and savings accounts, without moving
-- any money. The space's pool goals (audience_user_id NULL) draw on the shared, in-budget, visible
-- depository accounts; a person's private pool goals on their own private depository accounts.
-- What a goal holds is the sum of its events, so its history adds up; free money in a pool is the
-- pool's balance minus everything its goals hold. Goals measured on one account (account_id set)
-- work as before and have no events.
--
-- * kind: set_aside / take_back (a person, or an accepted proposal), move_in / move_out (between two
--   goals on the same pool, written in pairs with other_goal_id), leftover (a spending piggy bank's
--   month-end leftover put toward the goal), adjust (anything else a proposal changes).
-- * amount_minor: signed; positive adds to what the goal holds.
-- * actor: who did it: a user id, 'proposal:<prop id>' or 'leftover:<pig id>'.
-- * on_date: the day it happened in the space's time zone (the goal's chart goes by it).
CREATE TABLE goal_events (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    piggy_bank_id  TEXT NOT NULL REFERENCES piggy_banks(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_aside', 'take_back', 'move_in', 'move_out', 'leftover', 'adjust')),
    amount_minor   INTEGER NOT NULL CHECK (amount_minor != 0),
    other_goal_id  TEXT,
    actor          TEXT NOT NULL,
    on_date        TEXT NOT NULL,
    created_at     INTEGER NOT NULL
) STRICT;
CREATE INDEX goal_events_goal ON goal_events(piggy_bank_id, on_date);
CREATE INDEX goal_events_space ON goal_events(space_id);

-- A spending piggy bank's leftover can be put toward one of the space's pool goals (by id), which
-- then holds it at the month's end; leftover_to keeps the goal's name for older readers.
ALTER TABLE piggy_bank_amounts ADD COLUMN leftover_goal_id TEXT;

-- Proposals gain 'adjustments' (several goal and piggy bank changes, accepted as one).
CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view',
                                                 'goal', 'remove_goal', 'adjustments')),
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
