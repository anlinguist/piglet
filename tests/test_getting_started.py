"""The "Getting started" card (spaces.getting_started): steps worked out from the database for
the member asking, dismissed per member and space, and never in a demo."""

from __future__ import annotations

from piglet import demo, webpush
from piglet.db import now
from piglet.ids import new_id
from piglet.spaces import accept_invites_for, create_user, get_user, invite

from .test_proactive import _sub
from .test_server import call, env, sp  # noqa: F401  (fixture)


def steps(env, user_id, sid=None):  # noqa: F811
    r = call(env, user_id, "GET", f"/app/api/spaces/{sid or env.sid}")
    assert r.status_code == 200, r.text
    return r.json()["getting_started"]


def test_steps_follow_the_space_and_the_person(env):  # noqa: F811
    gs = steps(env, env.alex.id)
    assert gs == {"steps": {"bank": False, "piggy_banks": False, "invited": False, "notifications": False},
                  "done": False, "dismissed": False}

    # A bank: anyone's live connection in the space counts; a disconnected one doesn't.
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "public-sandbox-1"})
    assert steps(env, env.alex.id)["steps"]["bank"] is True
    env.db.execute("UPDATE connections SET status = 'disconnected' WHERE space_id = ?", (env.sid,))
    env.db.commit()
    assert steps(env, env.alex.id)["steps"]["bank"] is False
    env.db.execute("UPDATE connections SET status = 'ok' WHERE space_id = ?", (env.sid,))
    env.db.commit()

    # A piggy bank (a removed one doesn't count).
    pid = new_id("pig")
    env.db.execute("INSERT INTO piggy_banks (id, space_id, name, removed_from, created_by, created_at) "
                   "VALUES (?, ?, 'Groceries', '2020-01', ?, ?)", (pid, env.sid, env.alex.id, now()))
    env.db.commit()
    assert steps(env, env.alex.id)["steps"]["piggy_banks"] is False
    env.db.execute("UPDATE piggy_banks SET removed_from = NULL WHERE id = ?", (pid,))
    env.db.commit()
    assert steps(env, env.alex.id)["steps"]["piggy_banks"] is True

    # Invited: a waiting invite counts, a revoked one doesn't, and someone who joined does.
    iid = invite(env.db, env.sid, env.alex.id, "sam@example.com")
    assert steps(env, env.alex.id)["steps"]["invited"] is True
    env.db.execute("UPDATE invites SET revoked_at = ? WHERE id = ?", (now(), iid))
    env.db.commit()
    assert steps(env, env.alex.id)["steps"]["invited"] is False
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    sam = create_user(env.db, "sam@example.com", "Sam")
    accept_invites_for(env.db, sam)
    assert steps(env, env.alex.id)["steps"]["invited"] is True

    # Notifications are each person's own.
    webpush.subscribe(env.db, env.alex.id, webpush.parse_subscription(_sub()))
    alex, sams = steps(env, env.alex.id), steps(env, sam.id)
    assert alex == {"steps": {"bank": True, "piggy_banks": True, "invited": True, "notifications": True},
                    "done": True, "dismissed": False}
    assert sams["steps"]["notifications"] is False and sams["done"] is False


def test_dismissing_is_per_member_and_per_space(env):  # noqa: F811
    sam = create_user(env.db, "sam@example.com", "Sam")
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    accept_invites_for(env.db, sam)
    r = call(env, env.alex.id, "POST", sp(env) + "/getting-started/dismiss", {})
    assert r.status_code == 200
    assert steps(env, env.alex.id)["dismissed"] is True
    assert steps(env, sam.id)["dismissed"] is False
    # Dismissing twice keeps the first time; it needs membership like any space route.
    assert call(env, env.alex.id, "POST", sp(env) + "/getting-started/dismiss", {}).status_code == 200
    outsider = create_user(env.db, "eve@example.com", "Eve")
    assert call(env, outsider.id, "POST", sp(env) + "/getting-started/dismiss", {}).status_code == 404
    # Dismissing needs JSON from the app's origin, like every mutation.
    r = call(env, env.alex.id, "POST", sp(env) + "/getting-started/dismiss", headers={"origin": "https://evil.test"})
    assert r.status_code == 403


def test_never_in_a_demo(env):  # noqa: F811
    sid, _ = demo.get_or_create(env.db, get_user(env.db, env.alex.id))
    assert steps(env, env.alex.id, sid) is None
    # Jordan (a stand-in) doesn't count as someone invited, and the demo's banks don't leak into
    # the real space's steps.
    assert steps(env, env.alex.id)["steps"] == {"bank": False, "piggy_banks": False, "invited": False,
                                                  "notifications": False}


def test_someone_who_joins_a_set_up_space_gets_their_own_steps(env):  # noqa: F811
    # Alex has connected a bank and set up a piggy bank before Sam joins.
    call(env, env.alex.id, "POST", sp(env) + "/plaid/exchange", {"public_token": "public-sandbox-1"})
    env.db.execute("INSERT INTO piggy_banks (id, space_id, name, created_by, created_at) VALUES (?, ?, 'Groceries', ?, ?)",
                   (new_id("pig"), env.sid, env.alex.id, now()))
    env.db.commit()
    invite(env.db, env.sid, env.alex.id, "sam@example.com")
    sam = create_user(env.db, "sam@example.com", "Sam")
    accept_invites_for(env.db, sam)
    # Alex's bank isn't Sam's, piggy banks were already there, and members can't invite: Sam's
    # card is connecting their own banks and notifications.
    assert steps(env, sam.id) == {"steps": {"bank": False, "notifications": False}, "done": False, "dismissed": False}
    assert set(steps(env, env.alex.id)["steps"]) == {"bank", "piggy_banks", "invited", "notifications"}


def test_only_newcomers_see_it(env):  # noqa: F811
    from piglet.spaces import GETTING_STARTED_DAYS
    assert steps(env, env.alex.id) is not None
    env.db.execute("UPDATE memberships SET joined_at = ? WHERE space_id = ? AND user_id = ?",
                   (now() - GETTING_STARTED_DAYS * 86400 - 1, env.sid, env.alex.id))
    env.db.commit()
    assert steps(env, env.alex.id) is None
