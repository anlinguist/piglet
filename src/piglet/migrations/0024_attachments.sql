-- Files attached to conversation messages: photos (PNG, JPEG, WebP, GIF), PDFs and text files
-- (CSV, TXT, Markdown, JSON, OFX). See attachments.py.
--
-- The bytes aren't here: each file (and a PDF's first-page thumbnail) is Fernet-sealed on disk
-- beside the database, under attachments/<space_id>/<id>. A row is an upload until it's sent:
-- thread_id and message_id are set in the same transaction as the message, and from then on the
-- file is visible exactly to that thread's audience. Until then only its uploader can open it,
-- and retention.sweep deletes an upload nobody sent within an hour. Deleting the thread, the
-- uploader leaving (their private threads and unsent uploads), or deleting the space deletes the
-- rows and their files (purge.py).
--
-- * name: a cleaned display name (never used for storage); kind and mime come from the bytes.
-- * width/height: an image's pixel size; pages: a PDF's page count; thumb: a PDF thumbnail exists.
CREATE TABLE attachments (
    id           TEXT PRIMARY KEY,
    space_id     TEXT NOT NULL REFERENCES spaces(id),
    uploaded_by  TEXT NOT NULL REFERENCES users(id),
    thread_id    TEXT REFERENCES threads(id),
    message_id   TEXT REFERENCES messages(id),
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('image', 'pdf', 'text')),
    mime         TEXT NOT NULL,
    size         INTEGER NOT NULL,
    width        INTEGER,
    height       INTEGER,
    pages        INTEGER,
    thumb        INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL,
    CHECK ((thread_id IS NULL) = (message_id IS NULL))
) STRICT;
CREATE INDEX attachments_message ON attachments(message_id);
CREATE INDEX attachments_thread ON attachments(thread_id);
CREATE INDEX attachments_uploads ON attachments(space_id, uploaded_by, created_at);
