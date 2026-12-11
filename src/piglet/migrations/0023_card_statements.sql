-- Card statements, so a card's pay-down goal can measure the balance *carried* from statement to
-- statement rather than the current balance (goals.py). Plaid's /liabilities/get gives a card's
-- last statement balance and its issue date (last_statement_issue_date, which until now was only
-- kept in details_json). Each sync records the latest statement here, so the history builds up:
-- the carried balance on any day is the statement before it minus the payments and credits posted
-- to the card since, and "was the statement before paid in full?" needs the one before that.
--
-- * liabilities.last_statement_date: the latest statement's issue date, 'YYYY-MM-DD'.
-- * card_statements: one row per card statement seen (the balance as of its issue date, and the
--   payment due date reported with it, when that's after the statement). Visibility is the
--   account's, as everywhere; it goes with the account (purge.py).
ALTER TABLE liabilities ADD COLUMN last_statement_date TEXT;
UPDATE liabilities SET last_statement_date = json_extract(details_json, '$.last_statement_issue_date')
    WHERE json_valid(details_json) AND json_type(details_json, '$.last_statement_issue_date') = 'text';

CREATE TABLE card_statements (
    account_id      TEXT NOT NULL REFERENCES accounts(id),
    space_id        TEXT NOT NULL REFERENCES spaces(id),
    statement_date  TEXT NOT NULL,
    balance_minor   INTEGER NOT NULL,
    due_date        TEXT,
    updated_at      INTEGER NOT NULL,
    PRIMARY KEY (account_id, statement_date)
) STRICT;
CREATE INDEX card_statements_space ON card_statements(space_id);

INSERT INTO card_statements (account_id, space_id, statement_date, balance_minor, due_date, updated_at)
    SELECT account_id, space_id, last_statement_date, last_statement_balance_minor,
           CASE WHEN next_payment_due_date > last_statement_date THEN next_payment_due_date END, updated_at
    FROM liabilities
    WHERE kind = 'credit' AND last_statement_date IS NOT NULL AND last_statement_balance_minor IS NOT NULL;
