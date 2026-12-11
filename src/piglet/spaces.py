"""Users, spaces, memberships, invites, roles and account visibility.

A space is a group of people plus the banks they link into it (see docs/plans/data-model.md,
"Spaces"). A person can be in any number of spaces. Invites must be accepted: signing in
never joins a space by itself. Every space keeps at least one owner.

Removing someone from a space (or deleting one) also deletes data and Plaid Items; that part
is in ``purge.py``, because it talks to the provider outside the database transaction.

Demo spaces (``kind = 'demo'``, demo.py) are one person's sandbox with made-up data and a
stand-in partner (``users.stand_in``), who can never sign in. In a demo nobody can be invited,
removed or given another role (``refuse_in_demo``, 403 ``{"code": "demo"}`` from the API).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from . import access, categories
from .access import email_allowed  # noqa: F401  (kept importable from here)
from .db import now, transaction
from .ids import check_id, new_id

INVITE_TTL = 14 * 86400
NAME_MAX = 60


class AccessError(Exception):
    """The acting user isn't allowed to do this. The message is safe to show."""


class DemoRestricted(AccessError):
    """Not in a demo space (inviting, connecting banks, managing members). The API answers 403
    with ``{"code": "demo"}`` so the app can offer what to do instead (share a link)."""


@dataclass(frozen=True)
class User:
    id: str
    email: str
    display_name: str
    stand_in: bool = False      # a pretend person in a demo space: can never sign in
    deleted: bool = False


def _user(row: sqlite3.Row) -> User:
    return User(row["id"], row["email"], row["display_name"], bool(row["stand_in"]), row["deleted_at"] is not None)


def audit(db: sqlite3.Connection, space_id: str, actor: str, event: str, **detail: object) -> None:
    db.execute(
        "INSERT INTO audit_events (id, space_id, actor, event, detail_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_id("aud"), space_id, actor, event, json.dumps(detail) if detail else None, now()),
    )


# ----------------------------------------------------------------------- users --

def create_user(db: sqlite3.Connection, email: str, display_name: str,
                timezone: str = "UTC") -> User:
    email = email.strip().lower()
    if "@" not in email:
        raise ValueError("invalid email")
    uid = new_id("usr")
    db.execute(
        "INSERT INTO users (id, email, display_name, timezone, created_at) VALUES (?, ?, ?, ?, ?)",
        (uid, email, display_name.strip(), timezone, now()),
    )
    return User(uid, email, display_name.strip())


def get_user(db: sqlite3.Connection, user_id: str) -> User | None:
    row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _user(row) if row else None


def user_by_email(db: sqlite3.Connection, email: str) -> User | None:
    row = db.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    return _user(row) if row else None


DEMO_MODES = ("open", "list", "off")


def demo_mode(demo: bool | str) -> str:
    """``DEMO_ENABLED`` as a mode (``Settings.demo_mode``): 'open' (anyone who signs in gets a
    demo), 'list' (only the access list), 'off'. True and False are 'open' and 'off'."""
    mode = demo if isinstance(demo, str) else "open" if demo else "off"
    if mode not in DEMO_MODES:
        raise ValueError(f"unknown demo mode {mode!r}")
    return mode


def admits_email(db: sqlite3.Connection, email: str, allowed: frozenset[str], demo: bool | str = False) -> bool:
    """Whether this address gets in without being in a space: the access list (``access.level``:
    'full' always, 'demo' while demos are 'list' or 'open'), anyone while demos are 'open', or a
    live invite."""
    mode, lvl = demo_mode(demo), access.level(db, email, allowed)
    return (mode == "open" or lvl == "full" or (lvl == "demo" and mode == "list")
            or bool(pending_invites_for(db, email)))


def may_use_app(db: sqlite3.Connection, user: User, allowed: frozenset[str], demo: bool | str = False) -> bool:
    """Who may hold a session: anyone ``admits_email`` lets in, or a member of a real (standard)
    space. A demo of one's own doesn't count, so someone whose grant is removed (or who only had
    a demo when demos are turned off) is signed out, and their demo is swept after 30 days unused.
    Never a stand-in or a deleted account.

    Checked at sign-in and on every request, so removing someone from the access list, or from
    their last space with no invite left, signs them out on their next request unless something
    else still admits them.
    """
    if user.stand_in or user.deleted:
        return False
    return admits_email(db, user.email, allowed, demo) or db.execute(
        "SELECT 1 FROM memberships m JOIN spaces s ON s.id = m.space_id "
        "WHERE m.user_id = ? AND s.kind = 'standard' LIMIT 1", (user.id,)).fetchone() is not None


def may_use_demo(db: sqlite3.Connection, user: User, allowed: frozenset[str], demo: bool | str = False) -> bool:
    """Opening (or making) a demo: anyone while demos are 'open', the access list (either level,
    and ``ALLOWED_EMAILS``) while they're 'list', nobody while they're 'off'."""
    if user.stand_in or user.deleted:
        return False
    mode = demo_mode(demo)
    return mode == "open" or (mode == "list" and access.level(db, user.email, allowed) is not None)


def may_create_space(db: sqlite3.Connection, user: User, allowed: frozenset[str], demo: bool | str = False) -> bool:
    """Creating a real space: 'full' access (``ALLOWED_EMAILS`` or a full grant). With demos
    off, everyone who can sign in may (as before demos)."""
    if user.stand_in or user.deleted:
        return False
    return demo_mode(demo) == "off" or access.level(db, user.email, allowed) == "full"


def is_demo(db: sqlite3.Connection, space_id: str) -> bool:
    row = db.execute("SELECT kind FROM spaces WHERE id = ?", (space_id,)).fetchone()
    return row is not None and row["kind"] == "demo"


def refuse_in_demo(db: sqlite3.Connection, space_id: str, doing: str) -> None:
    if is_demo(db, space_id):
        raise DemoRestricted(f"You can't {doing} in the demo.")


# ---------------------------------------------------------------------- spaces --

def _clean_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a space needs a name")
    return " ".join(name.split())[:NAME_MAX]


def create_space(db: sqlite3.Connection, name: str, owner: User,
                 currency: str = "USD", timezone: str = "UTC", *, demo: bool = False) -> str:
    """``demo``: the owner's demo space (demo.py seeds it; one per person)."""
    name = _clean_name(name)
    sid = new_id("sp")
    with transaction(db):
        db.execute("INSERT INTO spaces (id, name, currency, timezone, created_at, kind, demo_for, last_active_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (sid, name, currency, timezone, now(), "demo" if demo else "standard",
                    owner.id if demo else None, now() if demo else None))
        db.execute("INSERT INTO memberships (space_id, user_id, role, joined_at) VALUES (?, ?, 'owner', ?)",
                   (sid, owner.id, now()))
        categories.seed(db, sid)
        audit(db, sid, owner.id, "space_created")
    return sid


def role(db: sqlite3.Connection, space_id: str, user_id: str) -> str | None:
    row = db.execute("SELECT role FROM memberships WHERE space_id = ? AND user_id = ?",
                     (space_id, user_id)).fetchone()
    return row["role"] if row else None


def require_member(db: sqlite3.Connection, space_id: str, user_id: str) -> str:
    r = role(db, space_id, user_id)
    if r is None:
        raise AccessError("not a member of this space")
    return r


def require_owner(db: sqlite3.Connection, space_id: str, user_id: str, doing: str) -> None:
    if require_member(db, space_id, user_id) != "owner":
        raise AccessError(f"only an owner of this space can {doing}")


def joined_by_invite_at(db: sqlite3.Connection, space_id: str, user_id: str) -> int | None:
    """When this member joined a space that already had a history: by accepting an invite, or
    their demo (seeded as if they joined it a day ago). None for whoever made a real space. The
    app hides log entries from before then behind "Earlier"."""
    row = db.execute("SELECT m.joined_at, m.invited, s.kind FROM memberships m JOIN spaces s ON s.id = m.space_id "
                     "WHERE m.space_id = ? AND m.user_id = ?", (space_id, user_id)).fetchone()
    return row["joined_at"] if row is not None and (row["invited"] or row["kind"] == "demo") else None


def spaces_for(db: sqlite3.Connection, user_id: str) -> list[str]:
    rows = db.execute("SELECT space_id FROM memberships WHERE user_id = ? ORDER BY joined_at",
                      (user_id,))
    return [r["space_id"] for r in rows]


def space_summaries(db: sqlite3.Connection, user_id: str) -> list[dict[str, object]]:
    """The spaces this user is in, for the switcher."""
    rows = db.execute(
        "SELECT s.id, s.name, s.kind, m.role, (SELECT count(*) FROM memberships x WHERE x.space_id = s.id) AS members "
        "FROM memberships m JOIN spaces s ON s.id = m.space_id WHERE m.user_id = ? ORDER BY m.joined_at",
        (user_id,))
    return [dict(r) for r in rows]


def members(db: sqlite3.Connection, space_id: str) -> list[User]:
    rows = db.execute(
        "SELECT u.* FROM users u JOIN memberships m ON m.user_id = u.id "
        "WHERE m.space_id = ? ORDER BY m.joined_at", (space_id,))
    return [_user(r) for r in rows]


def member_roles(db: sqlite3.Connection, space_id: str) -> dict[str, str]:
    rows = db.execute("SELECT user_id, role FROM memberships WHERE space_id = ?", (space_id,))
    return {r["user_id"]: r["role"] for r in rows}


def rename_space(db: sqlite3.Connection, space_id: str, actor_id: str, name: object) -> None:
    require_owner(db, space_id, actor_id, "rename it")
    clean = _clean_name(name)
    with transaction(db):
        db.execute("UPDATE spaces SET name = ? WHERE id = ?", (clean, space_id))
        audit(db, space_id, actor_id, "space_renamed")


LARGE_TXN_CHOICES = (100_00, 250_00, 500_00, 1000_00, 2500_00, 0)  # 0: off


def set_large_txn_threshold(db: sqlite3.Connection, space_id: str, actor_id: str, minor: object) -> None:
    """Large-charge alerts fire at or above this amount of money out (0 turns them off)."""
    require_owner(db, space_id, actor_id, "change alerts")
    if not isinstance(minor, int) or isinstance(minor, bool) or minor not in LARGE_TXN_CHOICES:
        raise ValueError("unsupported large-charge threshold")
    with transaction(db):
        db.execute("UPDATE spaces SET large_txn_minor = ? WHERE id = ?", (minor, space_id))
        audit(db, space_id, actor_id, "large_txn_threshold_set")


def set_role(db: sqlite3.Connection, space_id: str, actor_id: str, target_id: str, new_role: str) -> None:
    if new_role not in ("owner", "member"):
        raise ValueError("role must be 'owner' or 'member'")
    require_owner(db, space_id, actor_id, "change roles")
    refuse_in_demo(db, space_id, "change anyone's role")
    current = role(db, space_id, target_id)
    if current is None:
        raise AccessError("that person isn't in this space")
    if current == "owner" and new_role == "member" and _owner_count(db, space_id) == 1:
        raise AccessError("a space needs at least one owner; make someone else an owner first")
    with transaction(db):
        db.execute("UPDATE memberships SET role = ? WHERE space_id = ? AND user_id = ?",
                   (new_role, space_id, target_id))
        audit(db, space_id, actor_id, "role_changed", user_id=target_id, role=new_role)


def _owner_count(db: sqlite3.Connection, space_id: str) -> int:
    return db.execute("SELECT count(*) FROM memberships WHERE space_id = ? AND role = 'owner'",
                      (space_id,)).fetchone()[0]


def check_removal(db: sqlite3.Connection, space_id: str, actor_id: str, target_id: str) -> None:
    """Leaving (actor == target) is open to anyone but the last owner; removing others is for owners.
    Nobody leaves or is removed from a demo: it's deleted instead (purge.delete_space)."""
    refuse_in_demo(db, space_id, "remove anyone (to leave, delete the demo)")
    target_role = role(db, space_id, target_id)
    if actor_id == target_id:
        require_member(db, space_id, actor_id)
        if target_role == "owner" and _owner_count(db, space_id) == 1:
            if len(member_roles(db, space_id)) == 1:
                raise AccessError("you're the only one here; delete the space instead")
            raise AccessError("make someone else an owner before you leave")
        return
    require_owner(db, space_id, actor_id, "remove people")
    if target_role is None:
        raise AccessError("that person isn't in this space")


# --------------------------------------------------------------------- invites --

def invite(db: sqlite3.Connection, space_id: str, inviter_id: str, email: str) -> str:
    require_owner(db, space_id, inviter_id, "invite people")
    refuse_in_demo(db, space_id, "invite people")
    email = email.strip().lower()
    if "@" not in email or len(email) > 254:
        raise ValueError("invalid email")
    existing = user_by_email(db, email)
    if existing and role(db, space_id, existing.id):
        raise ValueError(f"{email} is already in this space")
    live = db.execute("SELECT id FROM invites WHERE space_id = ? AND email = ? AND accepted_at IS NULL "
                      "AND declined_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
                      (space_id, email, now())).fetchone()
    if live:
        return live["id"]
    iid = new_id("inv")
    with transaction(db):
        db.execute(
            "INSERT INTO invites (id, space_id, email, invited_by, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (iid, space_id, email, inviter_id, now(), now() + INVITE_TTL),
        )
        audit(db, space_id, inviter_id, "invite_created", invite_id=iid)  # not the address (RETENTION.md)
    return iid


_LIVE = "i.accepted_at IS NULL AND i.declined_at IS NULL AND i.revoked_at IS NULL AND i.expires_at > ?"


def pending_invites_for(db: sqlite3.Connection, email: str) -> list[sqlite3.Row]:
    """Live invites for this email, with the space's name and who sent them."""
    return db.execute(
        "SELECT i.id, i.space_id, i.created_at, i.expires_at, s.name AS space_name, "
        "u.display_name AS invited_by_name FROM invites i JOIN spaces s ON s.id = i.space_id "
        f"JOIN users u ON u.id = i.invited_by WHERE i.email = ? AND {_LIVE} ORDER BY i.created_at",
        (email.strip().lower(), now())).fetchall()


def invites_for_space(db: sqlite3.Connection, space_id: str) -> list[sqlite3.Row]:
    return db.execute(f"SELECT i.id, i.email, i.created_at, i.expires_at FROM invites i "
                      f"WHERE i.space_id = ? AND {_LIVE} ORDER BY i.created_at", (space_id, now())).fetchall()


GETTING_STARTED = ("bank", "piggy_banks", "invited", "notifications")


GETTING_STARTED_DAYS = 14  # for newcomers: it stops applying this long after someone joins


def getting_started(db: sqlite3.Connection, space_id: str, user_id: str) -> dict[str, Any] | None:
    """The "Getting started" steps for this member of a real space (None in a demo, or once
    they've been in it GETTING_STARTED_DAYS): each step
    worked out from the database, never stored, plus whether they dismissed the card.

    Every step is about the person asking, so someone who joins a space that's already set up
    gets their own: bank: they have a live connection here; piggy_banks (only if the space had
    none when they joined): the space has one; invited (owners only, since only they can
    invite): someone else (not a stand-in) is in it, or an invite is waiting; notifications:
    they have push on for at least one device. Steps that don't apply are left out."""
    sp = db.execute("SELECT kind FROM spaces WHERE id = ?", (space_id,)).fetchone()
    mem = db.execute("SELECT role, joined_at, getting_started_dismissed_at FROM memberships "
                     "WHERE space_id = ? AND user_id = ?", (space_id, user_id)).fetchone()
    if sp is None or mem is None or sp["kind"] == "demo" or now() - mem["joined_at"] > GETTING_STARTED_DAYS * 86400:
        return None
    one = lambda sql, *args: db.execute(sql, args).fetchone() is not None  # noqa: E731
    steps = {"bank": one("SELECT 1 FROM connections WHERE space_id = ? AND owner_user_id = ? "
                         "AND status != 'disconnected' LIMIT 1", space_id, user_id)}
    # Piggy banks someone else had made by the time they joined mean the space was already set up.
    # (Spending piggy banks only: goals are about balances, and someone's private goal says nothing.)
    if not one("SELECT 1 FROM piggy_banks WHERE space_id = ? AND kind = 'spend' AND created_by != ? "
               "AND created_at <= ? LIMIT 1", space_id, user_id, mem["joined_at"]):
        steps["piggy_banks"] = one("SELECT 1 FROM piggy_banks WHERE space_id = ? AND kind = 'spend' "
                                   "AND removed_from IS NULL LIMIT 1", space_id)
    if mem["role"] == "owner":
        steps["invited"] = (
            one("SELECT 1 FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.space_id = ? AND m.user_id != ? AND u.stand_in = 0 LIMIT 1", space_id, user_id)
            or one(f"SELECT 1 FROM invites i WHERE i.space_id = ? AND {_LIVE} LIMIT 1", space_id, now()))
    steps["notifications"] = one("SELECT 1 FROM push_subscriptions WHERE user_id = ? LIMIT 1", user_id)
    return {"steps": steps, "done": all(steps.values()),
            "dismissed": mem["getting_started_dismissed_at"] is not None}


def dismiss_getting_started(db: sqlite3.Connection, space_id: str, user_id: str) -> None:
    """Hide the card for this member of this space (only them, and only here)."""
    with transaction(db):
        db.execute("UPDATE memberships SET getting_started_dismissed_at = ? WHERE space_id = ? AND user_id = ? "
                   "AND getting_started_dismissed_at IS NULL", (now(), space_id, user_id))


def _own_invite(db: sqlite3.Connection, invite_id: object, user: User) -> sqlite3.Row:
    try:
        iid = check_id(invite_id, "inv")
    except ValueError:
        raise AccessError("invite not found") from None
    row = db.execute(f"SELECT i.* FROM invites i WHERE i.id = ? AND i.email = ? AND {_LIVE}",
                     (iid, user.email, now())).fetchone()
    if row is None:
        raise AccessError("invite not found")
    return row


def accept_invite(db: sqlite3.Connection, invite_id: object, user: User) -> str:
    """Join the space. A new membership gets its welcome note (welcome.py) in the same
    transaction, so there's exactly one per membership."""
    from . import welcome  # here: welcome.py reads through scope.py, which imports this module
    inv = _own_invite(db, invite_id, user)
    with transaction(db):
        joined = db.execute("INSERT OR IGNORE INTO memberships (space_id, user_id, role, joined_at, invited) "
                            "VALUES (?, ?, 'member', ?, 1)", (inv["space_id"], user.id, now())).rowcount
        db.execute("UPDATE invites SET accepted_at = ?, accepted_by = ? WHERE id = ?",
                   (now(), user.id, inv["id"]))
        audit(db, inv["space_id"], user.id, "invite_accepted")
        if joined:
            welcome.write(db, inv["space_id"], user.id)
    return inv["space_id"]


def decline_invite(db: sqlite3.Connection, invite_id: object, user: User) -> None:
    inv = _own_invite(db, invite_id, user)
    with transaction(db):
        db.execute("UPDATE invites SET declined_at = ? WHERE id = ?", (now(), inv["id"]))
        audit(db, inv["space_id"], user.id, "invite_declined")


def revoke_invite(db: sqlite3.Connection, space_id: str, actor_id: str, invite_id: object) -> None:
    require_owner(db, space_id, actor_id, "revoke invites")
    iid = check_id(invite_id, "inv")
    with transaction(db):
        n = db.execute(f"UPDATE invites AS i SET revoked_at = ? WHERE i.id = ? AND i.space_id = ? AND {_LIVE}",
                       (now(), iid, space_id, now())).rowcount
        if not n:
            raise AccessError("invite not found")
        audit(db, space_id, actor_id, "invite_revoked", invite_id=iid)


def accept_invites_for(db: sqlite3.Connection, user: User) -> list[str]:
    """Accept every live invite for this user (the CLI's stand-in for tapping Join)."""
    return [accept_invite(db, inv["id"], user) for inv in pending_invites_for(db, user.email)]


# --------------------------------------------------------------------- accounts --

def set_account_visibility(db: sqlite3.Connection, account_id: str, actor_id: str,
                           visibility: str) -> None:
    """Only the person who linked the account decides whether it is shared."""
    if visibility not in ("shared", "private"):
        raise ValueError("visibility must be 'shared' or 'private'")
    row = db.execute(
        "SELECT a.space_id, c.owner_user_id FROM accounts a "
        "JOIN connections c ON c.id = a.connection_id WHERE a.id = ?", (account_id,)).fetchone()
    if row is None:
        raise AccessError("account not found")
    require_member(db, row["space_id"], actor_id)
    if row["owner_user_id"] != actor_id:
        raise AccessError("only the person who linked this account can change who sees it")
    owner = actor_id if visibility == "private" else None
    with transaction(db):
        db.execute("UPDATE accounts SET visibility = ?, visibility_owner_id = ? WHERE id = ?",
                   (visibility, owner, account_id))
        audit(db, row["space_id"], actor_id, "account_visibility_changed",
              account_id=account_id, visibility=visibility)
