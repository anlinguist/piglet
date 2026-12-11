"""Pushes for conversation messages: Piglet's replies and people's shared messages go to everyone
the thread is for, except the author and anyone with the app open in that space."""

from __future__ import annotations

from piglet import conversation
from piglet.chat import Hub
from piglet.message_push import MessagePush


class Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, str]] = []

    def send(self, db, user_id, title, body, url="/app/"):
        self.sent.append((user_id, title, body, url))


def test_who_gets_pushed_for_a_message(home):
    rec = Recorder()
    mp = MessagePush(home.path, Hub(), rec)  # type: ignore[arg-type]
    shared = conversation.create_thread(home.db, home.sid, home.alex.id, shared=True, title="Groceries")
    mine = conversation.create_thread(home.db, home.sid, home.alex.id, shared=False, title="Gifts")

    # Alex in a shared conversation: Sam hears about it, not Alex, with a link to the thread.
    m = conversation.add_message(home.db, shared, author_kind="user", author_user_id=home.alex.id, text="Costco **run**?")
    assert mp.send(home.db, shared["id"], m["id"], set()) == [home.sam.id]
    assert rec.sent[-1] == (home.sam.id, "Alex · Groceries", "Costco run?",
                            f"/app/?space={home.sid}&thread={shared['id']}")

    # Piglet's reply goes to both, except whoever has the app open.
    r = conversation.add_message(home.db, shared, author_kind="piglet", text="You spent $120 there last week.")
    assert sorted(mp.send(home.db, shared["id"], r["id"], set())) == sorted([home.alex.id, home.sam.id])
    assert mp.send(home.db, shared["id"], r["id"], {home.sam.id}) == [home.alex.id]
    assert rec.sent[-1][1] == "Piglet · Groceries"

    # A private conversation is only ever Alex's.
    p = conversation.add_message(home.db, mine, author_kind="piglet", text="Here are some ideas.")
    assert mp.send(home.db, mine["id"], p["id"], set()) == [home.alex.id]
