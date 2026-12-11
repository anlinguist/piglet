from __future__ import annotations

import pytest

from piglet import conversation as cv
from piglet.spaces import AccessError, create_user
from piglet.scope import Audience


def test_threads_are_visible_by_audience(home):
    db, a, s = home.db, home.alex, home.sam
    shared = cv.create_thread(db, home.sid, a.id, shared=True, title="Trip")
    private = cv.create_thread(db, home.sid, a.id, shared=False, title="Gift for S")
    assert {t["title"] for t in cv.list_threads(db, home.sid, a.id)} == {"Trip", "Gift for S"}
    assert {t["title"] for t in cv.list_threads(db, home.sid, s.id)} == {"Trip"}
    assert cv.get_thread(db, shared["id"], s.id)["id"] == shared["id"]
    with pytest.raises(cv.ConversationError, match="not found"):
        cv.get_thread(db, private["id"], s.id)
    for bad in ("nope", None, "th_" + "0" * 26):
        with pytest.raises(cv.ConversationError):
            cv.get_thread(db, bad, a.id)


def test_outsiders_see_nothing(home):
    stranger = create_user(home.db, "x@example.com", "X")
    t = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    with pytest.raises(AccessError):
        cv.get_thread(home.db, t["id"], stranger.id)
    with pytest.raises(AccessError):
        cv.log(home.db, home.sid, stranger.id)


def test_log_is_filtered_per_viewer_and_has_thread_cards(home):
    db, a, s = home.db, home.alex, home.sam
    cv.create_thread(db, home.sid, a.id, shared=True)
    cv.create_thread(db, home.sid, a.id, shared=False)
    cv.add_log_entry(db, Audience(home.sid), kind="summary", text="Weekly summary")
    cv.add_log_entry(db, Audience(home.sid, a.id), kind="alert", text="Large charge on your card")
    mine = [(e["kind"], e["audience"]) for e in cv.log(db, home.sid, a.id)]
    hers = [(e["kind"], e["audience"]) for e in cv.log(db, home.sid, s.id) if e["label"] != "welcome"]
    assert sorted(mine) == sorted([("thread_card", "shared"), ("thread_card", "private"),
                                   ("summary", "shared"), ("alert", "private")])
    assert sorted(hers) == sorted([("thread_card", "shared"), ("summary", "shared")])


def test_threads_from_log_entries_never_widen(home):
    db, a, s = home.db, home.alex, home.sam
    private_alert = cv.add_log_entry(db, Audience(home.sid, a.id), kind="alert", text="Your card")
    shared_alert = cv.add_log_entry(db, Audience(home.sid), kind="alert", text="Dining at 90%")
    t1 = cv.create_thread(db, home.sid, a.id, shared=True, seed_log_entry_id=private_alert)
    assert (t1["audience"], t1["audience_user_id"]) == ("private", a.id)  # forced private
    t2 = cv.create_thread(db, home.sid, s.id, shared=False, seed_log_entry_id=shared_alert)
    assert (t2["audience"], t2["audience_user_id"]) == ("private", s.id)  # narrowing is fine
    with pytest.raises(cv.ConversationError):  # Sam can't seed from Alex's private alert
        cv.create_thread(db, home.sid, s.id, shared=False, seed_log_entry_id=private_alert)
    # The shared alert doesn't point at Sam's private thread (tests/test_visibility.py has more).
    entry = db.execute("SELECT thread_id FROM log_entries WHERE id = ?", (shared_alert,)).fetchone()
    assert entry["thread_id"] is None


def test_messages_and_memory_audiences(home):
    db, a, s = home.db, home.alex, home.sam
    t = cv.create_thread(db, home.sid, a.id, shared=True)
    m1 = cv.add_message(db, t, author_kind="user", author_user_id=a.id, text="  hi  ")
    m2 = cv.add_message(db, t, author_kind="piglet", text="Hello!")
    assert [m["id"] for m in cv.messages(db, t["id"])] == [m1["id"], m2["id"]]
    assert [m["id"] for m in cv.messages(db, t["id"], before=m2["id"])] == [m1["id"]]
    with pytest.raises(cv.ConversationError):
        cv.add_message(db, t, author_kind="user", author_user_id=a.id, text="   ")

    cv.remember(db, Audience(home.sid), "Saving for Japan in May")
    secret = cv.remember(db, Audience(home.sid, a.id), "Planning a surprise anniversary trip")
    shared_view = [m["text"] for m in cv.memories_for(db, Audience(home.sid))]
    assert shared_view == ["Saving for Japan in May"]
    assert len(cv.memories_for(db, Audience(home.sid, a.id))) == 2
    assert [m["text"] for m in cv.memories_for(db, Audience(home.sid, s.id))] == ["Saving for Japan in May"]
    with pytest.raises(cv.ConversationError):
        cv.forget(db, secret, s.id)
    cv.forget(db, secret, a.id)


def test_memory_caps_are_per_audience(home, monkeypatch):
    """Someone's private memories never fill the space's cap, or another member's."""
    db, a, s = home.db, home.alex, home.sam
    monkeypatch.setattr(cv, "MAX_MEMORIES", 2)
    for text in ("golf goals", "golf budget"):
        cv.remember(db, Audience(home.sid, s.id), text)
    with pytest.raises(cv.ConversationError, match="full"):
        cv.remember(db, Audience(home.sid, s.id), "one more")
    cv.remember(db, Audience(home.sid), "Japan in May")  # the space's own cap
    cv.remember(db, Audience(home.sid, a.id), "anniversary")  # and Alex's
    cv.remember(db, Audience(home.sid), "new car next year")
    with pytest.raises(cv.ConversationError, match="full"):
        cv.remember(db, Audience(home.sid), "one more")
    # Recall still sees the space's and the person's own, both caps' worth.
    assert len(cv.memories_for(db, Audience(home.sid, s.id))) == 4
    assert len(cv.memories_for(db, Audience(home.sid))) == 2
