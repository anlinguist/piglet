-- A transaction's date is the day it happened: Plaid's authorized_date when the bank sends one,
-- else its date (the posted date once posted). The posted date is kept in posted_date. Months,
-- piggy banks, alerts and everything shown use date, so a purchase made on the 30th counts in
-- that month even if it posts on the 2nd.
ALTER TABLE transactions ADD COLUMN posted_date TEXT;
UPDATE transactions SET posted_date = date, date = COALESCE(authorized_date, date);
