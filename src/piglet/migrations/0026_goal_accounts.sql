-- One payoff plan across several cards (goals.py, "Card payoff plans"): a pay-down goal's first card
-- stays piggy_banks.account_id, and any more cards it covers are rows here. Every card in a plan has
-- the same audience (all shared, or all one person's private cards), and a goal is shown only where
-- all its cards are in scope. A goal goes when any of its cards is disconnected (purge.py).
CREATE TABLE goal_accounts (
    piggy_bank_id  TEXT NOT NULL REFERENCES piggy_banks(id),
    account_id     TEXT NOT NULL REFERENCES accounts(id),
    space_id       TEXT NOT NULL REFERENCES spaces(id),
    PRIMARY KEY (piggy_bank_id, account_id)
) STRICT;
CREATE INDEX goal_accounts_account ON goal_accounts(account_id);
