-- Privacy (privacy.py): consent to the privacy policy, and deleted accounts.

ALTER TABLE users ADD COLUMN privacy_version TEXT;         -- the policy version they agreed to
ALTER TABLE users ADD COLUMN privacy_accepted_at INTEGER;
ALTER TABLE users ADD COLUMN deleted_at INTEGER;           -- set when the account is deleted (row kept, anonymized)
