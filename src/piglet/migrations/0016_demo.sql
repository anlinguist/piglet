-- piglet: foreign_keys off
-- Demo spaces (demo.py): anyone signed in can try Piglet in a space of their own, filled with
-- made-up data and a pretend partner. (The line above makes db.migrate run this with foreign
-- keys off, since it rebuilds connections, then check them before committing.)

-- A space is 'standard' or a 'demo'. A demo belongs to one person (demo_for), who has at most
-- one; last_active_at is when they last used it, for the 30-day sweep (retention.sweep).
ALTER TABLE spaces ADD COLUMN kind TEXT NOT NULL DEFAULT 'standard' CHECK (kind IN ('standard', 'demo'));
ALTER TABLE spaces ADD COLUMN demo_for TEXT REFERENCES users(id);
ALTER TABLE spaces ADD COLUMN last_active_at INTEGER;
CREATE UNIQUE INDEX spaces_demo_for ON spaces(demo_for) WHERE demo_for IS NOT NULL;

-- A stand-in: a pretend person in a demo space. It can never sign in: no Google account can be
-- bound to it (the trigger), sign-in refuses it (webauth.resolve_login), and it can never hold
-- a session (spaces.may_use_app). Its email is under the reserved .invalid domain.
ALTER TABLE users ADD COLUMN stand_in INTEGER NOT NULL DEFAULT 0;
CREATE TRIGGER users_stand_in_no_google AFTER UPDATE OF google_sub ON users
WHEN NEW.stand_in = 1 AND NEW.google_sub IS NOT NULL BEGIN
    SELECT RAISE(ABORT, 'a stand-in can never sign in');
END;
CREATE TRIGGER users_stand_in_no_google_insert AFTER INSERT ON users
WHEN NEW.stand_in = 1 AND NEW.google_sub IS NOT NULL BEGIN
    SELECT RAISE(ABORT, 'a stand-in can never sign in');
END;
CREATE TRIGGER users_no_late_stand_in AFTER UPDATE OF stand_in ON users
WHEN NEW.stand_in != OLD.stand_in BEGIN
    SELECT RAISE(ABORT, 'stand_in is fixed when the user is created');
END;

-- Connections gain the 'demo' provider: made-up banks with no access token, which nothing ever
-- syncs, refreshes or removes at a provider.
CREATE TABLE connections_new (
    id                TEXT PRIMARY KEY,
    space_id          TEXT NOT NULL REFERENCES spaces(id),
    owner_user_id     TEXT NOT NULL REFERENCES users(id),
    provider          TEXT NOT NULL CHECK (provider IN ('plaid', 'fake', 'demo')),
    provider_item_id  TEXT NOT NULL,
    institution_id    TEXT,
    institution_name  TEXT NOT NULL,
    credential_enc    BLOB,              -- Fernet ciphertext of the provider access token (none for demo)
    status            TEXT NOT NULL DEFAULT 'ok'
                      CHECK (status IN ('ok', 'reauth_required', 'error', 'disconnected')),
    status_detail     TEXT,
    sync_cursor       TEXT,
    last_synced_at    INTEGER,
    new_accounts_available INTEGER NOT NULL DEFAULT 0,
    created_at        INTEGER NOT NULL,
    refreshed_at      INTEGER,
    refreshed_by      TEXT REFERENCES users(id),
    products          TEXT NOT NULL DEFAULT '["transactions"]',
    UNIQUE (provider, provider_item_id),
    CHECK ((provider = 'demo') = (credential_enc IS NULL))
) STRICT;
INSERT INTO connections_new (id, space_id, owner_user_id, provider, provider_item_id, institution_id, institution_name,
                             credential_enc, status, status_detail, sync_cursor, last_synced_at, new_accounts_available,
                             created_at, refreshed_at, refreshed_by, products)
SELECT id, space_id, owner_user_id, provider, provider_item_id, institution_id, institution_name,
       credential_enc, status, status_detail, sync_cursor, last_synced_at, new_accounts_available,
       created_at, refreshed_at, refreshed_by, products FROM connections;
DROP TABLE connections;
ALTER TABLE connections_new RENAME TO connections;
CREATE INDEX connections_space ON connections(space_id);
