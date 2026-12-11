-- "Check for new transactions": asking the provider to fetch from the bank now (Plaid bills
-- each one), so it's rate-limited per connection and shows who asked.
ALTER TABLE connections ADD COLUMN refreshed_at INTEGER;
ALTER TABLE connections ADD COLUMN refreshed_by TEXT REFERENCES users(id);
