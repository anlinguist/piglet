"""Adjustments: several changes to goals and piggy banks that Piglet proposes as one card.

Piglet does the juggling ("we're $800 short across our goals", "move $200 from the car fund to
Lisbon", "raise Groceries to $800 and take it out of Lisbon"); a person accepts it. Piglet
proposes, a person accepts: the model never writes a set-aside, a target or an amount itself.
One proposal (kind ``adjustments``) is a list of changes:

* ``set_aside`` / ``take_back``: money for a pool goal (goals.py), from or back to its pool's free
  money. Nothing moves between real accounts.
* ``move``: from one pool goal to another on the same pool (free money doesn't change).
* ``target``: a goal's target amount and/or date (goals.clean, from this month on).
* ``monthly_amount``: a spending piggy bank's monthly amount from this month on (piggy_banks.clean;
  its categories and leftover rule stay).

``clean`` validates the list as a whole, in order, for a conversation's ``Scope``: each goal must be
visible there (a private goal, and so a private pool, only in its owner's private conversation),
a take-back or move can't use more than the goal holds at that point, and a pool's free money is
checked after every change (a list that sets aside more than it frees needs that much free; one
that only takes back or moves is fine even when the pool is short). Private and shared changes
aren't mixed in one card, so its note goes to exactly the people it's about. ``describe`` and
``card`` write the summary and the card's rows from the database; ``apply`` runs ``clean`` again
under the thread's scope and writes everything in the caller's transaction, all or nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date
from typing import Any

from . import goals, piggy_banks
from .goals import GoalError, fmt, pool
from .scope import Audience, Scope
from .spaces import audit, require_member

ACTIONS = ("set_aside", "take_back", "move", "target", "monthly_amount")
MAX_CHANGES = 20


def _amount(value: Any, what: str = "amount", *, zero: bool = False) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or (value == 0 and not zero) \
            or value > goals.MAX_SET_ASIDE:
        raise GoalError(f"{what} must be more than zero" if not zero else f"{what} must be zero or more")
    return value


def _pool_goal(db: sqlite3.Connection, scope: Scope, goal_id: Any) -> sqlite3.Row:
    g = _goal(db, scope, goal_id)
    if g["account_id"] is not None:
        raise GoalError(f"{g['name']} follows {goals.label(g)}'s balance, so there's nothing to set aside or move; "
                        "change its target instead")
    return g


def _goal(db: sqlite3.Connection, scope: Scope, goal_id: Any) -> sqlite3.Row:
    try:
        return goals.get(db, scope, goal_id)
    except GoalError as e:
        if str(e) == "goal not found":
            raise GoalError("goal not found here. A private goal can only be changed in its owner's private "
                            "conversation with Piglet") from None
        raise


def clean(db: sqlite3.Connection, scope: Scope, raw: Any, today: date) -> list[dict[str, Any]]:
    """Validate a list of changes (amounts in minor units) for a conversation with this scope.
    Returns them normalized, ready to store. Run again on the stored list when it's accepted."""
    if not isinstance(raw, list) or not raw:
        raise GoalError("list at least one change")
    if len(raw) > MAX_CHANGES:
        raise GoalError(f"at most {MAX_CHANGES} changes in one proposal")
    month = today.strftime("%Y-%m")
    out: list[dict[str, Any]] = []
    held: dict[str, int] = {}                     # pool goal -> what it holds after the changes so far
    net: dict[str | None, int] = defaultdict(int)  # pool owner -> set aside minus taken back
    owners: set[str | None] = set()               # whose things this touches (None: the space's)
    seen: set[tuple[str, str]] = set()

    def holds(g: sqlite3.Row) -> int:
        if g["id"] not in held:
            held[g["id"]] = goals.held(db, g["id"])
        return held[g["id"]]

    for c in raw:
        if not isinstance(c, dict):
            raise GoalError("each change must be an object")
        action = c.get("action")
        if action not in ACTIONS:
            raise GoalError("action must be set_aside, take_back, move, target or monthly_amount")
        if action in ("set_aside", "take_back"):
            g = _pool_goal(db, scope, c.get("goal_id"))
            amount = _amount(c.get("amount_minor"))
            if action == "take_back" and amount > holds(g):
                raise GoalError(f"{g['name']} holds {fmt(holds(g), g['currency'])}, so that's the most it can give back")
            held[g["id"]] = holds(g) + (amount if action == "set_aside" else -amount)
            net[g["audience_user_id"]] += amount if action == "set_aside" else -amount
            owners.add(g["audience_user_id"])
            out.append({"action": action, "goal_id": g["id"], "amount_minor": amount})
        elif action == "move":
            a, b = _pool_goal(db, scope, c.get("goal_id")), _pool_goal(db, scope, c.get("to_goal_id"))
            if a["id"] == b["id"]:
                raise GoalError("a move needs two different goals")
            if a["audience_user_id"] != b["audience_user_id"]:
                raise GoalError(f"{a['name']} and {b['name']} draw on different accounts, so money can't move "
                                "between them; take it back from one and set it aside for the other")
            amount = _amount(c.get("amount_minor"))
            if amount > holds(a):
                raise GoalError(f"{a['name']} holds {fmt(holds(a), a['currency'])}, so that's the most it can move")
            held[a["id"]] = holds(a) - amount
            held[b["id"]] = holds(b) + amount
            owners.add(a["audience_user_id"])
            out.append({"action": "move", "goal_id": a["id"], "to_goal_id": b["id"], "amount_minor": amount})
        elif action == "target":
            g = _goal(db, scope, c.get("goal_id"))
            if ("target", g["id"]) in seen:
                raise GoalError(f"{g['name']}'s target is changed twice")
            seen.add(("target", g["id"]))
            target = g["target_minor"] if c.get("target_minor") is None else c.get("target_minor")
            date_in = c.get("target_date")
            target_date = (None if date_in == "none" else g["target_date"] if date_in in (None, "") else date_in)
            spec = goals.clean(db, scope, {"goal_id": g["id"], "target_minor": target, "target_date": target_date},
                               today)
            if (spec.target_minor, spec.target_date) == (g["target_minor"], g["target_date"]):
                raise GoalError(f"that's {g['name']}'s target already")
            owners.add(g["audience_user_id"])
            # Stored explicitly ("none": no date), so checking it again on apply reads the same.
            out.append({"action": "target", "goal_id": g["id"], "target_minor": spec.target_minor,
                        "target_date": spec.target_date or "none"})
        else:  # monthly_amount
            bank = piggy_banks._bank(db, scope.space_id, c.get("piggy_bank_id"), month)
            if ("monthly", bank["id"]) in seen:
                raise GoalError(f"{bank['name']} is changed twice")
            seen.add(("monthly", bank["id"]))
            amount = _amount(c.get("amount_minor"), "monthly amount", zero=True)
            _item(db, scope.space_id, bank["id"], amount, month)  # validates it as a piggy bank change
            owners.add(None)
            out.append({"action": "monthly_amount", "piggy_bank_id": bank["id"], "amount_minor": amount,
                        "month": month})
    if len(owners) > 1:
        raise GoalError("propose changes to private goals separately from the space's goals and piggy banks")
    # Free money, after all the changes: a set-aside only uses what's free.
    for owner, n in net.items():
        if n > 0:
            p = pool(db, scope.space_id, owner)
            if n > p.free_minor:
                raise GoalError(f"that sets aside {fmt(n, p.currency)} more than it takes back, and "
                                f"{goals.free_text(p)}")
    return out


def _item(db: sqlite3.Connection, space_id: str, piggy_bank_id: str, amount: int, month: str) -> piggy_banks.Item:
    """A piggy bank as it is this month, with a new monthly amount (its categories and leftover rule stay)."""
    b = next((r for r in piggy_banks._active(db, space_id, month) if r["id"] == piggy_bank_id), None)
    if b is None:
        raise piggy_banks.PiggyBankError("piggy bank not found")
    raw = {"piggy_bank_id": b["id"], "name": b["name"], "category_ids": json.loads(b["category_ids"]),
           "new_categories": [], "leftover": b["leftover"], "leftover_to": b["leftover_to"],
           "leftover_goal_id": b["leftover_goal_id"] if b["leftover"] == "put_toward" else None}
    return piggy_banks.clean(db, space_id, [raw], [amount])[0]


def owner_of(db: sqlite3.Connection, space_id: str, changes: list[dict[str, Any]]) -> str | None:
    """Whose these changes are: a person (private goals), or None (the space's)."""
    for c in changes:
        if c.get("goal_id"):
            row = db.execute("SELECT audience_user_id FROM piggy_banks WHERE id = ? AND space_id = ?",
                             (c["goal_id"], space_id)).fetchone()
            if row is not None and row["audience_user_id"] is not None:
                return row["audience_user_id"]
    return None


def apply(db: sqlite3.Connection, scope: Scope, actor_id: str, proposal_id: str, stored: list[dict[str, Any]],
          today: date) -> None:
    """Apply an accepted adjustments proposal, as stored, under the thread's scope: validated again
    (things may have changed since), then written together in the caller's transaction."""
    require_member(db, scope.space_id, actor_id)
    try:
        changes = clean(db, scope, stored, today)
    except piggy_banks.PiggyBankError as e:
        raise GoalError(str(e)) from None
    via = f"proposal:{proposal_id}"
    for c in changes:
        if c["action"] in ("set_aside", "take_back"):
            g = goals.get(db, scope, c["goal_id"])
            goals.record(db, g, c["action"], c["amount_minor"] if c["action"] == "set_aside" else -c["amount_minor"],
                         via, today)
        elif c["action"] == "move":
            a, b = goals.get(db, scope, c["goal_id"]), goals.get(db, scope, c["to_goal_id"])
            goals.record(db, a, "move_out", -c["amount_minor"], via, today, other_goal_id=b["id"])
            goals.record(db, b, "move_in", c["amount_minor"], via, today, other_goal_id=a["id"])
        elif c["action"] == "target":
            g = goals.get(db, scope, c["goal_id"])
            spec = goals.clean(db, scope, {"goal_id": g["id"], "target_minor": c["target_minor"],
                                           "target_date": _date(c)}, today)
            goals.save(db, scope.space_id, actor_id, spec, today)
        else:
            item = _item(db, scope.space_id, c["piggy_bank_id"], c["amount_minor"], c["month"])
            piggy_banks.save(db, scope.space_id, actor_id, [item], c["month"])
    audit(db, scope.space_id, actor_id, "goal_adjustments", proposal_id=proposal_id, changes=len(changes))


def _date(c: dict[str, Any]) -> str | None:
    return None if c["target_date"] == "none" else c["target_date"]


# ---------------------------------------------------------------- summaries --
# Built from validated values and database names, never model text.

def _name(db: sqlite3.Connection, pid: str) -> str:
    return db.execute("SELECT name FROM piggy_banks WHERE id = ?", (pid,)).fetchone()["name"]


def card(db: sqlite3.Connection, scope: Scope, changes: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """The proposal card's rows: each change in plain words, and each touched pool's free money after."""
    cur = db.execute("SELECT currency FROM spaces WHERE id = ?", (scope.space_id,)).fetchone()["currency"]
    rows: list[dict[str, Any]] = []
    net: dict[str | None, int] = defaultdict(int)
    for c in changes:
        a = c["action"]
        if a in ("set_aside", "take_back"):
            g = goals.get(db, scope, c["goal_id"])
            net[g["audience_user_id"]] += c["amount_minor"] if a == "set_aside" else -c["amount_minor"]
            rows.append({"action": a, "name": g["name"], "amount_minor": c["amount_minor"]})
        elif a == "move":
            g = goals.get(db, scope, c["goal_id"])
            net[g["audience_user_id"]] += 0
            rows.append({"action": a, "name": g["name"], "to": _name(db, c["to_goal_id"]),
                         "amount_minor": c["amount_minor"]})
        elif a == "target":
            g = goals.get(db, scope, c["goal_id"])
            rows.append({"action": a, "name": g["name"], "amount_minor": c["target_minor"],
                         "was_minor": g["target_minor"], "target_date": _date(c),
                         "was_date": g["target_date"]})
        else:
            b = next(r for r in piggy_banks._active(db, scope.space_id, c["month"]) if r["id"] == c["piggy_bank_id"])
            rows.append({"action": a, "name": b["name"], "amount_minor": c["amount_minor"],
                         "was_minor": b["amount_minor"], "month": c["month"]})
    pools = []
    for owner, n in net.items():
        p = pool(db, scope.space_id, owner)
        pools.append({"key": "shared" if owner is None else "mine", "free_after_minor": p.free_minor - n,
                      "short_after_minor": max(0, n - p.free_minor)})
    return {"kind": "adjustments", "currency": cur, "items": rows, "pools": pools,
            "private": owner_of(db, scope.space_id, changes) is not None}


def describe(db: sqlite3.Connection, scope: Scope, changes: list[dict[str, Any]], today: date) -> str:
    """"Goal changes:\\n• Set aside $500 for Lisbon trip\\n• ...\\nFree in the shared accounts after
    this: $1,200. Nothing moves between accounts." """
    c = card(db, scope, changes, today)
    cur = c["currency"]
    money = lambda m: fmt(m, cur)  # noqa: E731
    lines = ["Changes to your goals" + (" and piggy banks" if any(r["action"] == "monthly_amount" for r in c["items"])
                                         else "") + ":"]
    for r in c["items"]:
        a = r["action"]
        if a == "set_aside":
            lines.append(f"• Set aside {money(r['amount_minor'])} for {r['name']}")
        elif a == "take_back":
            lines.append(f"• Take {money(r['amount_minor'])} back from {r['name']}")
        elif a == "move":
            lines.append(f"• Move {money(r['amount_minor'])} from {r['name']} to {r['to']}")
        elif a == "target":
            by = f" by {goals.date_text(r['target_date'])}" if r["target_date"] else ", no date"
            was = f"{money(r['was_minor'])}" + (f" by {goals.date_text(r['was_date'])}" if r["was_date"] else "")
            lines.append(f"• {r['name']}: {money(r['amount_minor'])}{by} (was {was})")
        else:
            lines.append(f"• {r['name']}: {money(r['amount_minor'])} a month from "
                         f"{piggy_banks.month_label(r['month'])} (was {money(r['was_minor'])})")
    tail = []
    for p in c["pools"]:
        where = "the shared accounts" if p["key"] == "shared" else "your own accounts"
        tail.append(f"Free in {where} after this: {money(max(0, p['free_after_minor']))}"
                    + (f" (still {money(p['short_after_minor'])} short)" if p["short_after_minor"] else "") + ".")
    if any(r["action"] in ("set_aside", "take_back", "move") for r in c["items"]):
        tail.append("Nothing moves between accounts.")
    if c["private"]:
        tail.append("Only you will see it.")
    return "\n".join(lines) + ("\n" + " ".join(tail) if tail else "")


def note_audience(db: sqlite3.Connection, space_id: str, changes: list[dict[str, Any]]) -> Audience:
    """Who hears that it was accepted: the private goals' person, else the space."""
    owner = owner_of(db, space_id, changes)
    return Audience(space_id, owner)

