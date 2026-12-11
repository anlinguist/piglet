-- The order each person keeps their piggy banks in on their own home screen (piggy_views.py).
-- Personal, like views: one person's order never changes anyone else's. piggy_banks.position
-- stays the space's order (changed by proposals), the default for everyone who hasn't arranged
-- theirs and for Piglet's lists. Leaving the space or deleting the account deletes these rows,
-- as does deleting the space (purge.py).
CREATE TABLE piggy_bank_order (
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    user_id        TEXT NOT NULL REFERENCES users(id),
    piggy_bank_id  TEXT NOT NULL REFERENCES piggy_banks(id),
    position       INTEGER NOT NULL,
    updated_at     INTEGER NOT NULL,
    PRIMARY KEY (space_id, user_id, piggy_bank_id)
) STRICT;
