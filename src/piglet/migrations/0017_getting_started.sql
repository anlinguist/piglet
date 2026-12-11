-- The "Getting started" card at the top of a real space's log (spaces.getting_started): each
-- member can dismiss it for themselves. NULL: still showing (until every step is done).
ALTER TABLE memberships ADD COLUMN getting_started_dismissed_at INTEGER;
