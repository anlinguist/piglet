"""Joining a space that already has history: the welcome note (welcome.py) and what the app
needs to fold older log entries into "Earlier in …" (space.joined_at, the log's more/earlier).
Visibility of the note itself is in test_visibility.py."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from piglet import conversation as cv, purge, welcome
from piglet.categories import ids_by_key
from piglet.ids import new_id
from piglet.scope import Audience
from piglet.spaces import (
    AccessError, accept_invite, accept_invites_for, create_space, create_user, invite, joined_by_invite_at,
)

from .conftest import make_piggy_bank
from .test_spaces import api  # noqa: F401  (the app API fixture)


def welcomes(db, space_id):
    return db.execute("SELECT * FROM log_entries WHERE space_id = ? AND label = 'welcome' ORDER BY id",
                      (space_id,)).fetchall()


def this_month(tz="America/Denver"):
    return datetime.now(ZoneInfo(tz)).strftime("%Y-%m")


def join(db, space_id, inviter, email, name):
    invite(db, space_id, inviter.id, email)
    user = create_user(db, email, name)
    assert accept_invites_for(db, user) == [space_id]
    return user


def test_the_note_names_people_shared_accounts_and_piggy_banks(home):
    db = home.db
    cats = ids_by_key(db, home.sid)
    make_piggy_bank(db, home.sid, home.alex.id, "Groceries", 60_000, this_month(), category_ids=[cats["groceries"]])
    make_piggy_bank(db, home.sid, home.alex.id, "Eating out", 40_000, this_month(), category_ids=[cats["dining"]])
    pat = join(db, home.sid, home.alex, "pat@example.com", "Pat")
    note = [w for w in welcomes(db, home.sid) if w["audience_user_id"] == pat.id]
    assert [w["text"] for w in note] == [
        "You joined **Home** with Alex and Sam. 1 account is shared here. Banks you connect are shared with "
        "everyone here too, unless you make them private.\n\nPiggy banks: Groceries and Eating out."]
    # The space's creator never gets one; Sam got hers when she joined (before any banks).
    assert {w["audience_user_id"] for w in welcomes(db, home.sid)} == {home.sam.id, pat.id}
    sams = next(w["text"] for w in welcomes(db, home.sid) if w["audience_user_id"] == home.sam.id)
    assert sams == ("You joined **Home** with Alex. No accounts are shared here yet. Banks you connect are shared "
                    "with everyone here, unless you make them private.\n\n"
                    "There are no piggy banks yet. Piglet can help set some up.")


def test_wording_follows_the_data(db):
    alex = create_user(db, "alex@example.com", "Alex")
    sid = create_space(db, "Fun_*money*", alex)
    sam = join(db, sid, alex, "sam@example.com", "Sam")
    pat = join(db, sid, alex, "pat@example.com", "Pat")
    riley = join(db, sid, alex, "riley@example.com", "Riley")
    first = welcome.text(db, sid, riley.id).split(". ")[0]
    assert first == r"You joined **Fun\_\*money\*** with Alex, Sam and Pat"  # the name as literal text
    for i in range(3):
        db.execute("INSERT INTO connections (id, space_id, owner_user_id, provider, provider_item_id, "
                   "institution_name, credential_enc, created_at) VALUES (?, ?, ?, 'fake', ?, 'Bank', x'00', 0)",
                   (f"conn_{i}", sid, sam.id, f"item-{i}"))
    acct_ids = []
    for i, vis in enumerate(("shared", "shared", "private")):
        aid = new_id("acct")
        acct_ids.append(aid)
        db.execute("INSERT INTO accounts (id, space_id, connection_id, provider_account_id, name, type, currency, "
                   "visibility, visibility_owner_id, created_at) VALUES (?, ?, ?, ?, 'A', 'depository', 'USD', ?, ?, 0)",
                   (aid, sid, f"conn_{i}", f"p{i}", vis, sam.id if vis == "private" else None))
    assert "2 accounts are shared here." in welcome.text(db, sid, pat.id)
    db.execute("UPDATE accounts SET hidden = 1 WHERE id = ?", (acct_ids[0],))  # hidden: out of every scope
    assert "1 account is shared here." in welcome.text(db, sid, pat.id)


def test_at_most_once_per_membership_and_again_after_rejoining(home):
    db = home.db
    pat = join(db, home.sid, home.alex, "pat@example.com", "Pat")
    assert len([w for w in welcomes(db, home.sid) if w["audience_user_id"] == pat.id]) == 1
    # Accepting a second invite to a space you're already in writes nothing.
    db.execute("INSERT INTO invites (id, space_id, email, invited_by, created_at, expires_at) "
               "VALUES ('inv_01J00000000000000000000000', ?, 'pat@example.com', ?, 0, 9999999999)",
               (home.sid, home.alex.id))
    accept_invite(db, "inv_01J00000000000000000000000", pat)
    with pytest.raises(AccessError):
        accept_invite(db, "inv_01J00000000000000000000000", pat)
    assert len([w for w in welcomes(db, home.sid) if w["audience_user_id"] == pat.id]) == 1
    # Leaving deletes it with Pat's other private entries; joining again is a new membership.
    purge.remove_member(db, home.provider, home.box, home.sid, pat.id, pat.id)
    assert not [w for w in welcomes(db, home.sid) if w["audience_user_id"] == pat.id]
    invite(db, home.sid, home.alex.id, "pat@example.com")
    accept_invites_for(db, pat)
    assert len([w for w in welcomes(db, home.sid) if w["audience_user_id"] == pat.id]) == 1


def test_joined_at_and_earlier_entries(home):
    db = home.db
    for i in range(cv.LOG_PAGE + 5):
        cv.add_log_entry(db, Audience(home.sid), kind="summary", text=f"before {i}")
    cv.add_log_entry(db, Audience(home.sid, home.alex.id), kind="alert", text="Alex only")
    pat = join(db, home.sid, home.alex, "pat@example.com", "Pat")
    joined = joined_by_invite_at(db, home.sid, pat.id)
    assert joined is not None and joined_by_invite_at(db, home.sid, home.alex.id) is None
    # Everything above happened "earlier" (the clock ticks in seconds).
    db.execute("UPDATE log_entries SET created_at = ? WHERE space_id = ? AND label IS NOT 'welcome'",
               (joined - 60, home.sid))
    cv.add_log_entry(db, Audience(home.sid), kind="summary", text="after")

    rows, more, earlier = cv.log_page(db, home.sid, pat.id)
    assert (len(rows), more, earlier) == (cv.LOG_PAGE, True, True)
    assert [r["text"] for r in rows[:2]] == ["after", rows[1]["text"]] and rows[1]["label"] == "welcome"
    older, more2, _ = cv.log_page(db, home.sid, pat.id, before=rows[-1]["id"])
    assert not more2 and older[-1]["text"] == "before 0"
    assert "Alex only" not in [r["text"] for r in rows + older]  # only what Pat may read, as always
    # Alex made the space: nothing is ever "earlier" for them.
    assert cv.log_page(db, home.sid, home.alex.id)[2] is False


def test_the_api_exposes_joined_at_and_the_log_page(api):  # noqa: F811
    detail = api.call(api.sam, "GET", api.sp()).json()
    assert detail["space"]["joined_at"] == joined_by_invite_at(api.db, api.sid, api.sam.id) is not None
    assert api.call(api.alex, "GET", api.sp()).json()["space"]["joined_at"] is None
    log = api.call(api.sam, "GET", api.sp() + "/log").json()
    assert (log["more"], log["earlier"]) == (False, False)
    assert [(e["kind"], e["label"], e["shared"]) for e in log["entries"]] == [("piglet_note", "welcome", False)]
    assert api.call(api.alex, "GET", api.sp() + "/log").json()["entries"] == []
