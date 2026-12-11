"""Push notifications for conversation messages: Piglet's replies, and people's messages in
shared conversations.

ChatRunner calls ``on_turn_finished`` when Piglet's turn ends, and chat_routes calls ``notify``
when someone posts. Everyone the thread is for (its audience: everyone in the space, or the one
person in a private thread) gets the start of the message, opening that conversation, except
whoever wrote it and anyone with the app open in that space right now (a live stream in the
``Hub``), who sees it arrive anyway. A message with only files previews as "📎 receipt.pdf". Weekly summaries and alerts are pushed by proactive.py.

People's messages are coalesced: each person hears about someone's messages in a conversation
at most once a minute (``COALESCE_SECONDS``); the push opens the conversation, where the rest
are waiting. Piglet's replies are one per turn and always pushed.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

import anyio

from . import attachments
from .chat import Hub, Turn
from .db import connect
from .logs import log_event
from .proactive import push_preview
from .webpush import WebPush, is_stand_in

logger = logging.getLogger(__name__)

COALESCE_SECONDS = 60  # one push per person, conversation and minute for people's messages
_MAX_RECENT = 10_000   # remembered (person, conversation) pairs before old ones are dropped


class MessagePush:
    def __init__(self, db_path: str | Path, hub: Hub, push: WebPush,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._db_path = db_path
        self._hub = hub
        self._push = push
        self._tasks: set[asyncio.Task] = set()
        self._clock = clock
        self._recent: dict[tuple[str, str], float] = {}  # (user, thread) -> when last pushed a person's message
        self._lock = threading.Lock()  # sends run in worker threads

    def _coalesced(self, user_id: str, thread_id: str) -> bool:
        """True if ``user_id`` heard about a person's message in this thread within the window;
        otherwise remembers that they are hearing about one now."""
        t = self._clock()
        with self._lock:
            last = self._recent.get((user_id, thread_id))
            if last is not None and t - last < COALESCE_SECONDS:
                return True
            if len(self._recent) >= _MAX_RECENT:
                self._recent = {k: v for k, v in self._recent.items() if t - v < COALESCE_SECONDS}
            self._recent[(user_id, thread_id)] = t
            return False

    def on_turn_finished(self, turn: Turn) -> None:
        message_id = (turn.result or {}).get("message_id")
        if message_id and turn.thread_id is not None:
            self.notify(turn.audience.space_id, turn.thread_id, message_id)

    def notify(self, space_id: str, thread_id: str, message_id: str) -> None:
        """From the event loop: push this message in the background."""
        # Who's watching is decided now, on the loop; sending is blocking, so it runs off it.
        watching = self._hub.live_users(space_id)
        task = asyncio.get_running_loop().create_task(
            anyio.to_thread.run_sync(self._send, thread_id, message_id, watching))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _send(self, thread_id: str, message_id: str, watching: set[str]) -> None:
        db = connect(self._db_path)
        try:
            self.send(db, thread_id, message_id, watching)
        except Exception as e:  # the reply is already saved and shown in the app
            log_event(logger, logging.WARNING, "message_push_failed", exc=type(e).__name__)
        finally:
            db.close()

    def send(self, db: sqlite3.Connection, thread_id: str, message_id: str, watching: set[str]) -> list[str]:
        """Push the message to everyone the thread is for, except its author and anyone watching.
        Returns who got it."""
        row = db.execute("SELECT m.text, m.author_kind, m.author_user_id, u.display_name AS author, t.space_id, "
                         "t.audience, t.audience_user_id, t.title, s.name AS space FROM messages m "
                         "JOIN threads t ON t.id = m.thread_id JOIN spaces s ON s.id = t.space_id "
                         "LEFT JOIN users u ON u.id = m.author_user_id "
                         "WHERE m.id = ? AND m.thread_id = ? AND m.author_kind IN ('piglet', 'user')",
                         (message_id, thread_id)).fetchone()
        if row is None:
            return []
        # A message that's only files previews as "📎 receipt.pdf": the names go only to the
        # people the thread is for (below), who can open the files anyway.
        files = attachments.for_messages(db, [message_id]).get(message_id, [])
        preview = push_preview(row["text"]) if row["text"].strip() else attachments.summary(files)[:180]
        if not preview:
            return []
        if is_stand_in(db, row["author_user_id"]):
            return []  # a demo's pretend partner's (seeded) messages never notify anyone
        sender = "Piglet" if row["author_kind"] == "piglet" else (row["author"] or "Someone")
        users = ([r["user_id"] for r in db.execute("SELECT user_id FROM memberships WHERE space_id = ?",
                                                  (row["space_id"],))]
                 if row["audience"] == "shared" else [row["audience_user_id"]])
        topic = " ".join(row["title"].split())
        sent = []
        for uid in users:
            if uid in watching or uid == row["author_user_id"] or is_stand_in(db, uid):
                continue
            if row["author_kind"] == "user" and self._coalesced(uid, thread_id):
                continue
            n_spaces = db.execute("SELECT count(*) FROM memberships WHERE user_id = ?", (uid,)).fetchone()[0]
            title = sender + (f" · {topic[:40]}" if topic else "") + (f" · {row['space']}" if n_spaces > 1 else "")
            try:
                self._push.send(db, uid, title, preview,
                                url=f"/app/?space={row['space_id']}&thread={thread_id}")
                sent.append(uid)
            except Exception as e:
                log_event(logger, logging.WARNING, "message_push_failed", user_id=uid, exc=type(e).__name__)
        return sent
