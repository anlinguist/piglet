-- Investments (holdings and the securities they're in) and liabilities (card and loan terms).
-- A connection records what it was linked for: 'transactions' (banks and cards, with consent
-- to liabilities) or 'investments' (brokerage and retirement accounts). Visibility follows the
-- account, like everything else.

ALTER TABLE connections ADD COLUMN products TEXT NOT NULL DEFAULT '["transactions"]';

CREATE TABLE securities (
    id                    TEXT PRIMARY KEY,
    space_id              TEXT NOT NULL REFERENCES spaces(id),
    provider_security_id  TEXT NOT NULL,
    name                  TEXT NOT NULL,
    ticker                TEXT,
    type                  TEXT,
    close_price_minor     INTEGER,
    currency              TEXT NOT NULL,
    updated_at            INTEGER NOT NULL,
    UNIQUE (space_id, provider_security_id)
) STRICT;

CREATE TABLE holdings (
    account_id        TEXT NOT NULL REFERENCES accounts(id),
    security_id       TEXT NOT NULL REFERENCES securities(id),
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    quantity          TEXT NOT NULL,     -- decimal string: shares can be fractional
    price_minor       INTEGER,
    value_minor       INTEGER,
    cost_basis_minor  INTEGER,
    currency          TEXT NOT NULL,
    updated_at        INTEGER NOT NULL,
    PRIMARY KEY (account_id, security_id)
) STRICT;

CREATE TABLE liabilities (
    account_id                    TEXT PRIMARY KEY REFERENCES accounts(id),
    space_id                      TEXT NOT NULL REFERENCES spaces(id),
    kind                          TEXT NOT NULL CHECK (kind IN ('credit', 'mortgage', 'student')),
    apr_percent                   REAL,  -- a rate, not money
    minimum_payment_minor         INTEGER,
    next_payment_due_date         TEXT,
    last_statement_balance_minor  INTEGER,
    last_payment_minor            INTEGER,
    last_payment_date             TEXT,
    details_json                  TEXT,
    updated_at                    INTEGER NOT NULL
) STRICT;
