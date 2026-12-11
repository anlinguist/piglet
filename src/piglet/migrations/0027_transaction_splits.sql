-- Splitting a purchase across piggy banks (splits.py): a $300 Costco run as $220 of Groceries and
-- $80 of Home. A split purchase counts toward each piggy bank by its part instead of by its category
-- or a sort; its parts add up to the purchase (sync.py keeps them so when the amount changes on
-- posting, and moves them from a pending purchase to its posted one). Only spending on the space's
-- budget accounts is split, like everything piggy banks count; the parts go with the purchase.
CREATE TABLE transaction_splits (
    transaction_id  TEXT NOT NULL REFERENCES transactions(id),
    space_id        TEXT NOT NULL REFERENCES spaces(id),
    piggy_bank_id   TEXT NOT NULL REFERENCES piggy_banks(id),
    amount_minor    INTEGER NOT NULL CHECK (amount_minor > 0),
    created_by      TEXT NOT NULL REFERENCES users(id),
    created_at      INTEGER NOT NULL,
    PRIMARY KEY (transaction_id, piggy_bank_id)
) STRICT;
CREATE INDEX transaction_splits_bank ON transaction_splits(piggy_bank_id);
