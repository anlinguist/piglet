-- What people say about a detected subscription or bill (recurring.py):
--   cancelled_at   they cancelled it (status 'cancelled_by_user'): gone from the list, and a charge
--                  after this time is flagged
--   not_recurring  Piglet was wrong: never shown, and never re-detected as new
--   paid_back_at   work (or someone) pays it back: its charges from now on are left out of piggy
--                  banks, and it's kept out of the monthly total
ALTER TABLE recurring_series ADD COLUMN cancelled_at INTEGER;
ALTER TABLE recurring_series ADD COLUMN not_recurring INTEGER NOT NULL DEFAULT 0;
ALTER TABLE recurring_series ADD COLUMN paid_back_at INTEGER;
