-- Passkeys (WebAuthn): phishing-resistant step-up before sensitive actions (passkeys.py).

CREATE TABLE passkeys (
    id               TEXT PRIMARY KEY,           -- base64url credential id
    user_id          TEXT NOT NULL REFERENCES users(id),
    public_key       BLOB NOT NULL,              -- COSE public key
    sign_count       INTEGER NOT NULL DEFAULT 0,
    name             TEXT NOT NULL,
    backed_up        INTEGER NOT NULL DEFAULT 0, -- synced passkey (e.g. iCloud Keychain)
    created_at       INTEGER NOT NULL,
    last_used_at     INTEGER
) STRICT;
CREATE INDEX passkeys_user ON passkeys(user_id);

-- Step-up is per session: a passkey check in this browser, not "somewhere".
ALTER TABLE web_sessions ADD COLUMN stepped_up_at INTEGER;
ALTER TABLE web_sessions ADD COLUMN challenge TEXT;               -- base64url, single use
ALTER TABLE web_sessions ADD COLUMN challenge_kind TEXT;          -- 'register' | 'authenticate'
ALTER TABLE web_sessions ADD COLUMN challenge_expires INTEGER;
