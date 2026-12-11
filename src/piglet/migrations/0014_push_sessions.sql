-- A push subscription belongs to the sign-in that made it: signing out, or the session expiring or
-- being deleted any other way, stops notifications to that device. Rows from before this have no
-- session and stay until the app next refreshes them (Notifications re-subscribes) or the device
-- signs out (logout also takes the device's endpoint).
ALTER TABLE push_subscriptions ADD COLUMN session_hash TEXT;  -- web_sessions.token_hash
CREATE INDEX push_subscriptions_session ON push_subscriptions(session_hash);

CREATE TRIGGER web_sessions_end_push AFTER DELETE ON web_sessions BEGIN
    DELETE FROM push_subscriptions WHERE session_hash = OLD.token_hash;
END;
