-- piglet: foreign_keys off
-- A funding order for goals (goals.py, "Funding order"): which goal gets money first. A goal with a
-- funding_order waits while an earlier one (lower number, same audience: the space's goals, or one
-- person's own) isn't reached: it asks for nothing and is never "behind". NULL: not in the order.
-- Set by accepting a proposal (propose_funding_order), so proposals gain 'funding_order'.
ALTER TABLE piggy_banks ADD COLUMN funding_order INTEGER CHECK (funding_order IS NULL OR funding_order > 0);

CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view',
                                                 'goal', 'remove_goal', 'adjustments', 'funding_order')),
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
