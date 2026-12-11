-- App lock (passkeys.py): a session can read data only until ``unlocked_until``. A passkey check
-- sets it a minute ahead and every request while the app is open moves it on, so a session that's
-- been idle for a minute (the app closed or in the background) has to unlock again.
ALTER TABLE web_sessions ADD COLUMN unlocked_until INTEGER;
