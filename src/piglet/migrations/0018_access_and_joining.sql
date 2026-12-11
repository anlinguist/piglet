-- The operator's access list (access.py, managed with `piglet-admin access`): who may sign in
-- besides people in a space, people with a live invite and ALLOWED_EMAILS. 'full' may also create
-- real spaces; 'demo' may only use the demo (when DEMO_ENABLED allows it). The email is
-- lowercased by access.normalize. Kept until removed, or until that person deletes their account.
CREATE TABLE access_grants (
    email       TEXT PRIMARY KEY,
    level       TEXT NOT NULL CHECK (level IN ('demo', 'full')),
    granted_at  INTEGER NOT NULL,
    note        TEXT
) STRICT;

-- Whether this member joined by accepting an invite (0: they made the space, or it's their demo).
-- The app hides log entries from before an invited member joined behind "Earlier in …".
-- Everyone who joined so far by invite has an accepted invite on record (accept_invite sets it).
ALTER TABLE memberships ADD COLUMN invited INTEGER NOT NULL DEFAULT 0 CHECK (invited IN (0, 1));
UPDATE memberships SET invited = 1 WHERE EXISTS (
    SELECT 1 FROM invites i WHERE i.space_id = memberships.space_id AND i.accepted_by = memberships.user_id);
