-- Piglet schema v1 (squashed before the first deploy). See docs/plans/data-model.md.
-- Conventions: ids are prefixed ULIDs (TEXT); timestamps are unix seconds (INTEGER);
-- calendar dates are 'YYYY-MM-DD' (TEXT); money is integer minor units with
-- negative = money out of the account. Every space-owned row carries space_id.

-- Identity and sharing ------------------------------------------------------

CREATE TABLE users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    google_sub    TEXT UNIQUE,          -- bound on first Google sign-in
    github_id     TEXT UNIQUE,          -- numeric GitHub id, for the MCP connector
    timezone      TEXT NOT NULL DEFAULT 'UTC',
    created_at    INTEGER NOT NULL
) STRICT;

CREATE TABLE spaces (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    timezone    TEXT NOT NULL DEFAULT 'UTC',
    created_at  INTEGER NOT NULL
) STRICT;

CREATE TABLE memberships (
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    user_id       TEXT NOT NULL REFERENCES users(id),
    role          TEXT NOT NULL CHECK (role IN ('owner', 'member')),
    joined_at     INTEGER NOT NULL,
    PRIMARY KEY (space_id, user_id)
) STRICT;
CREATE INDEX memberships_user ON memberships(user_id);

CREATE TABLE invites (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    email         TEXT NOT NULL COLLATE NOCASE,
    invited_by    TEXT NOT NULL REFERENCES users(id),
    created_at    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL,
    accepted_at   INTEGER,
    accepted_by   TEXT REFERENCES users(id),
    declined_at   INTEGER,
    revoked_at    INTEGER
) STRICT;
CREATE INDEX invites_email ON invites(email);

-- Bank data -----------------------------------------------------------------

CREATE TABLE connections (
    id                TEXT PRIMARY KEY,
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    owner_user_id     TEXT NOT NULL REFERENCES users(id),
    provider          TEXT NOT NULL CHECK (provider IN ('plaid', 'fake')),
    provider_item_id  TEXT NOT NULL,
    institution_id    TEXT,
    institution_name  TEXT NOT NULL,
    credential_enc    BLOB NOT NULL,     -- Fernet ciphertext of the provider access token
    status            TEXT NOT NULL DEFAULT 'ok'
                      CHECK (status IN ('ok', 'reauth_required', 'error', 'disconnected')),
    status_detail     TEXT,
    sync_cursor       TEXT,
    last_synced_at    INTEGER,
    new_accounts_available INTEGER NOT NULL DEFAULT 0,
    created_at        INTEGER NOT NULL,
    UNIQUE (provider, provider_item_id)
) STRICT;
CREATE INDEX connections_space ON connections(space_id);

CREATE TABLE accounts (
    id                   TEXT PRIMARY KEY,
    connection_id        TEXT NOT NULL REFERENCES connections(id),
    space_id             TEXT NOT NULL REFERENCES spaces(id),
    provider_account_id  TEXT NOT NULL,
    name                 TEXT NOT NULL,
    official_name        TEXT,
    mask                 TEXT,
    type                 TEXT NOT NULL
                         CHECK (type IN ('depository', 'credit', 'loan', 'investment', 'other')),
    subtype              TEXT,
    currency             TEXT NOT NULL,
    visibility           TEXT NOT NULL DEFAULT 'shared'
                         CHECK (visibility IN ('shared', 'private')),
    visibility_owner_id  TEXT REFERENCES users(id),
    include_in_budget    INTEGER NOT NULL DEFAULT 1,
    hidden               INTEGER NOT NULL DEFAULT 0,
    closed_at            INTEGER,           -- no longer returned by the provider
    created_at           INTEGER NOT NULL,
    UNIQUE (connection_id, provider_account_id),
    CHECK ((visibility = 'shared' AND visibility_owner_id IS NULL)
        OR (visibility = 'private' AND visibility_owner_id IS NOT NULL))
) STRICT;
CREATE INDEX accounts_space ON accounts(space_id);

CREATE TABLE balance_snapshots (
    account_id       TEXT NOT NULL REFERENCES accounts(id),
    as_of_date       TEXT NOT NULL,
    current_minor    INTEGER,
    available_minor  INTEGER,
    limit_minor      INTEGER,
    PRIMARY KEY (account_id, as_of_date)
) STRICT;

CREATE TABLE categories (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    key           TEXT,                 -- stable key for seeded categories ('dining'); NULL for custom
    name          TEXT NOT NULL,
    grp           TEXT NOT NULL CHECK (grp IN ('needs', 'wants', 'savings', 'income', 'transfer', 'other')),
    parent_id     TEXT REFERENCES categories(id),
    icon          TEXT,
    archived      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (space_id, key),
    UNIQUE (space_id, name)
) STRICT;

CREATE TABLE recurring_series (
    id                     TEXT PRIMARY KEY,
    space_id               TEXT NOT NULL REFERENCES spaces(id),
    account_id             TEXT REFERENCES accounts(id),
    merchant_name          TEXT NOT NULL,
    category_id            TEXT REFERENCES categories(id),
    cadence                TEXT NOT NULL CHECK (cadence IN ('weekly', 'biweekly', 'monthly', 'yearly', 'irregular')),
    expected_amount_minor  INTEGER,
    last_amount_minor      INTEGER,
    next_expected_date     TEXT,
    status                 TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled_by_user', 'stale')),
    detected_by            TEXT NOT NULL CHECK (detected_by IN ('provider', 'piglet', 'user')),
    confirmed              INTEGER NOT NULL DEFAULT 0,
    created_at             INTEGER NOT NULL
) STRICT;

CREATE TABLE transactions (
    id                        TEXT PRIMARY KEY,
    account_id                TEXT NOT NULL REFERENCES accounts(id),
    space_id                  TEXT NOT NULL REFERENCES spaces(id),
    provider_txn_id           TEXT NOT NULL,
    date                      TEXT NOT NULL,   -- posted date (or pending date while pending)
    authorized_date           TEXT,
    pending                   INTEGER NOT NULL,
    pending_provider_txn_id   TEXT,            -- for a posted row: the pending row it replaced
    amount_minor              INTEGER NOT NULL,
    currency                  TEXT NOT NULL,
    raw_description           TEXT NOT NULL,
    merchant_name             TEXT,
    provider_category         TEXT,            -- Plaid personal_finance_category.primary
    provider_category_detailed TEXT,
    category_id               TEXT REFERENCES categories(id),
    category_source           TEXT CHECK (category_source IN ('user', 'rule', 'provider', 'agent')),
    is_transfer               INTEGER NOT NULL DEFAULT 0,
    transfer_pair_id          TEXT REFERENCES transactions(id),
    recurring_series_id       TEXT REFERENCES recurring_series(id),
    note                      TEXT,
    reviewed_by               TEXT REFERENCES users(id),
    reviewed_at               INTEGER,
    removed_at                INTEGER,
    created_at                INTEGER NOT NULL,
    updated_at                INTEGER NOT NULL,
    UNIQUE (account_id, provider_txn_id)
) STRICT;
CREATE INDEX transactions_account_date ON transactions(account_id, date);
CREATE INDEX transactions_space_date ON transactions(space_id, date);

-- Planning layer --------------------------------------------------------------

CREATE TABLE categorization_rules (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    match_kind    TEXT NOT NULL CHECK (match_kind IN ('merchant', 'description_contains')),
    match_value   TEXT NOT NULL COLLATE NOCASE,
    category_id   TEXT NOT NULL REFERENCES categories(id),
    created_by    TEXT NOT NULL,      -- a user id, or 'piglet' for an accepted proposal
    created_at    INTEGER NOT NULL
) STRICT;

CREATE TABLE budgets (
    id              TEXT PRIMARY KEY,
    space_id        TEXT NOT NULL REFERENCES spaces(id),
    category_id     TEXT NOT NULL REFERENCES categories(id),
    amount_minor    INTEGER NOT NULL CHECK (amount_minor >= 0),
    rollover        INTEGER NOT NULL DEFAULT 0,
    effective_from  TEXT NOT NULL,    -- 'YYYY-MM': applies from this month until superseded
    created_by      TEXT NOT NULL REFERENCES users(id),
    created_at      INTEGER NOT NULL,
    UNIQUE (space_id, category_id, effective_from)
) STRICT;

CREATE TABLE goals (
    id                 TEXT PRIMARY KEY,
    space_id           TEXT NOT NULL REFERENCES spaces(id),
    name               TEXT NOT NULL,
    target_minor       INTEGER NOT NULL,
    target_date        TEXT,
    linked_account_id  TEXT REFERENCES accounts(id),
    created_by         TEXT NOT NULL REFERENCES users(id),
    status             TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'achieved', 'abandoned')),
    created_at         INTEGER NOT NULL
) STRICT;

-- Conversation ------------------------------------------------------------------
-- Audience: 'shared' (every member) or 'private' (audience_user_id only).

CREATE TABLE threads (
    id                 TEXT PRIMARY KEY,
    space_id           TEXT NOT NULL REFERENCES spaces(id),
    audience           TEXT NOT NULL CHECK (audience IN ('shared', 'private')),
    audience_user_id   TEXT REFERENCES users(id),
    created_by         TEXT NOT NULL REFERENCES users(id),
    title              TEXT NOT NULL DEFAULT '',
    seed_log_entry_id  TEXT,
    archived           INTEGER NOT NULL DEFAULT 0,
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL,
    CHECK ((audience = 'shared' AND audience_user_id IS NULL)
        OR (audience = 'private' AND audience_user_id IS NOT NULL))
) STRICT;
CREATE INDEX threads_space ON threads(space_id, updated_at);

CREATE TABLE log_entries (
    id                TEXT PRIMARY KEY,
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    audience          TEXT NOT NULL CHECK (audience IN ('shared', 'private')),
    audience_user_id  TEXT REFERENCES users(id),
    kind              TEXT NOT NULL CHECK (kind IN ('summary', 'alert', 'piglet_note', 'thread_card')),
    label             TEXT,
    author_kind       TEXT NOT NULL CHECK (author_kind IN ('piglet', 'system')),
    text              TEXT NOT NULL DEFAULT '',
    parts_json        TEXT,
    payload_json      TEXT,
    thread_id         TEXT REFERENCES threads(id),
    created_at        INTEGER NOT NULL,
    CHECK ((audience = 'shared' AND audience_user_id IS NULL)
        OR (audience = 'private' AND audience_user_id IS NOT NULL))
) STRICT;
CREATE INDEX log_entries_space ON log_entries(space_id, created_at);

CREATE TABLE messages (
    id              TEXT PRIMARY KEY,
    thread_id       TEXT NOT NULL REFERENCES threads(id),
    author_kind     TEXT NOT NULL CHECK (author_kind IN ('user', 'piglet', 'system')),
    author_user_id  TEXT REFERENCES users(id),
    text            TEXT NOT NULL DEFAULT '',
    parts_json      TEXT,
    in_reply_to     TEXT REFERENCES messages(id),
    created_at      INTEGER NOT NULL,
    CHECK ((author_kind = 'user') = (author_user_id IS NOT NULL))
) STRICT;
CREATE INDEX messages_thread ON messages(thread_id, id);

CREATE TABLE read_cursors (
    user_id       TEXT NOT NULL REFERENCES users(id),
    target        TEXT NOT NULL,     -- 'log' or a thread id
    last_read_id  TEXT NOT NULL,
    PRIMARY KEY (user_id, target)
) STRICT;

CREATE TABLE memories (
    id                 TEXT PRIMARY KEY,
    space_id           TEXT NOT NULL REFERENCES spaces(id),
    audience           TEXT NOT NULL CHECK (audience IN ('shared', 'private')),
    audience_user_id   TEXT REFERENCES users(id),
    text               TEXT NOT NULL,
    source_message_id  TEXT REFERENCES messages(id),
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL,
    CHECK ((audience = 'shared' AND audience_user_id IS NULL)
        OR (audience = 'private' AND audience_user_id IS NOT NULL))
) STRICT;

-- Ops ---------------------------------------------------------------------------

CREATE TABLE sync_runs (
    id             TEXT PRIMARY KEY,
    connection_id  TEXT NOT NULL REFERENCES connections(id),
    reason         TEXT NOT NULL,     -- 'link' | 'webhook' | 'poll' | 'manual'
    started_at     INTEGER NOT NULL,
    finished_at    INTEGER,
    added          INTEGER NOT NULL DEFAULT 0,
    modified       INTEGER NOT NULL DEFAULT 0,
    removed        INTEGER NOT NULL DEFAULT 0,
    error          TEXT
) STRICT;
CREATE INDEX sync_runs_connection ON sync_runs(connection_id, started_at);

CREATE TABLE audit_events (
    id            TEXT PRIMARY KEY,
    space_id      TEXT NOT NULL REFERENCES spaces(id),
    actor         TEXT NOT NULL,      -- a user id, 'piglet' or 'system'
    event         TEXT NOT NULL,
    detail_json   TEXT,
    created_at    INTEGER NOT NULL
) STRICT;
CREATE INDEX audit_events_space ON audit_events(space_id, created_at);

-- Web sessions and Plaid webhooks -------------------------------------------

CREATE TABLE web_sessions (
    token_hash  TEXT PRIMARY KEY,        -- sha256 of the cookie value; the token itself is never stored
    user_id     TEXT NOT NULL REFERENCES users(id),
    created_at  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL
) STRICT;
CREATE INDEX web_sessions_user ON web_sessions(user_id);

CREATE TABLE user_profiles (
    user_id     TEXT PRIMARY KEY REFERENCES users(id),
    given_name  TEXT NOT NULL DEFAULT '',
    picture     TEXT NOT NULL DEFAULT '',  -- only lh3.googleusercontent.com URLs
    last_space_id TEXT REFERENCES spaces(id) -- the space the app opens to
) STRICT;

-- Verified webhooks only: type/code/item, never the payload.
CREATE TABLE webhook_events (
    id             INTEGER PRIMARY KEY,
    received_at    INTEGER NOT NULL,
    webhook_type   TEXT NOT NULL,
    webhook_code   TEXT NOT NULL,
    item_id        TEXT,
    connection_id  TEXT REFERENCES connections(id),
    action         TEXT NOT NULL          -- what Piglet did: 'sync_queued', 'status:reauth_required', 'ignored', ...
) STRICT;
CREATE INDEX webhook_events_received ON webhook_events(received_at);

-- Agent: proposals (agent-initiated space writes awaiting a member) and token usage

CREATE TABLE proposals (
    id            TEXT PRIMARY KEY,
    space_id  TEXT NOT NULL REFERENCES spaces(id),
    thread_id     TEXT NOT NULL REFERENCES threads(id),
    message_id    TEXT REFERENCES messages(id),      -- the Piglet message that made it
    kind          TEXT NOT NULL CHECK (kind IN ('set_category', 'add_rule', 'set_budget')),
    payload_json  TEXT NOT NULL,                      -- validated arguments, applied as-is on accept
    summary       TEXT NOT NULL,                      -- server-built, never model text
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'declined', 'failed')),
    decided_by    TEXT REFERENCES users(id),
    decided_at    INTEGER,
    result        TEXT,
    created_at    INTEGER NOT NULL
) STRICT;
CREATE INDEX proposals_thread ON proposals(thread_id, status);

CREATE TABLE usage_daily (
    user_id  TEXT NOT NULL REFERENCES users(id),
    day      TEXT NOT NULL,                           -- space-local YYYY-MM-DD
    tokens   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
) STRICT;
