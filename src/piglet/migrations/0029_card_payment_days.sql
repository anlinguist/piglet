-- piglet: foreign_keys off
-- The day someone likes to pay a card (forecast.py): "I pay my cards on the 15th". A card's
-- payments are forecast on that day of the month instead of its due date. One row per card; its
-- visibility is the card's. Set by accepting a proposal, so proposals gain 'card_payment_day'. It
-- goes with the card (purge.py).
CREATE TABLE card_payment_days (
    account_id   TEXT PRIMARY KEY REFERENCES accounts(id),
    space_id     TEXT NOT NULL REFERENCES spaces(id),
    pay_day      INTEGER NOT NULL CHECK (pay_day BETWEEN 1 AND 31),
    created_by   TEXT NOT NULL REFERENCES users(id),
    created_at   INTEGER NOT NULL
) STRICT;

CREATE TABLE proposals_new (
    id             TEXT PRIMARY KEY,
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    message_id     TEXT REFERENCES messages(id),
    kind           TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget', 'exclude',
                                                 'piggy_banks', 'piggy_move', 'remove_piggy_bank',
                                                 'automation', 'remove_automation', 'my_view',
                                                 'goal', 'remove_goal', 'adjustments', 'funding_order',
                                                 'expected_money', 'remove_expected_money',
                                                 'card_payment_day')),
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
