-- Plaid's webhook verification keys (public keys), as fetched: kept so a restart doesn't have to
-- fetch the current one again before a webhook can be checked (webhooks.py). Swept 90 days after
-- Plaid says a key expired (retention.py).
CREATE TABLE webhook_keys (
    kid         TEXT PRIMARY KEY,
    jwk_json    TEXT NOT NULL,
    expired_at  INTEGER,
    fetched_at  INTEGER NOT NULL
) STRICT;
