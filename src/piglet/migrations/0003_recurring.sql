-- Recurring charges detected by Piglet (recurring.py). A series belongs to one account, so
-- its visibility is that account's.

ALTER TABLE recurring_series ADD COLUMN match_key TEXT;              -- normalized merchant (+ |amount when split)
ALTER TABLE recurring_series ADD COLUMN amount_kind TEXT CHECK (amount_kind IN ('fixed', 'variable'));
ALTER TABLE recurring_series ADD COLUMN currency TEXT;
ALTER TABLE recurring_series ADD COLUMN previous_amount_minor INTEGER;
ALTER TABLE recurring_series ADD COLUMN last_date TEXT;
ALTER TABLE recurring_series ADD COLUMN last_txn_id TEXT;
ALTER TABLE recurring_series ADD COLUMN first_txn_id TEXT;           -- the charge that made it recurring
ALTER TABLE recurring_series ADD COLUMN updated_at INTEGER;
CREATE UNIQUE INDEX recurring_series_account_key ON recurring_series(account_id, match_key);
CREATE INDEX transactions_recurring_series ON transactions(recurring_series_id);
