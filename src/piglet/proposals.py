"""Accepting and declining Piglet's proposals.

A proposal is applied exactly as stored (``payload_json``, validated when it was made)
by the member who accepts it, through the same ``planning`` functions a person would
use, under the scope of the thread it came from. Anyone who can read that thread can
decide, except a proposal that belongs to one person (``owner_user_id``: a ``my_view``
change to how they see the piggy banks), which only that person can accept or decline; a
decision is final, and of two overlapping accepts only one applies. Accepted
changes other than recategorizing post a note to the log, for an audience set by
``_note_audience``: never wider than the thread, except for changes to shared things
everyone already sees (piggy banks, a shared automation's removal). Piggy bank changes
are validated again when they're applied (``piggy_banks.clean``), since things may have
changed since.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import adjustments, automations, conversation, expected, forecast, goals, piggy_banks, piggy_views, planning
from .db import now, transaction
from .spaces import AccessError, get_user
from .ids import check_id
from .scope import Audience, scope_for


class ProposalError(Exception):
    """Safe to show."""


def get(db: sqlite3.Connection, proposal_id: Any, user_id: str) -> sqlite3.Row:
    try:
        pid = check_id(proposal_id, "prop")
    except ValueError:
        raise ProposalError("proposal not found") from None
    row = db.execute("SELECT * FROM proposals WHERE id = ?", (pid,)).fetchone()
    if row is None:
        raise ProposalError("proposal not found")
    try:
        conversation.get_thread(db, row["thread_id"], user_id)
    except (conversation.ConversationError, AccessError):
        raise ProposalError("proposal not found") from None
    return row


def view(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "kind": row["kind"], "summary": row["summary"], "status": row["status"],
            "decided_by": row["decided_by"], "decided_at": row["decided_at"], "result": row["result"],
            "for_user_id": row["owner_user_id"]}


SUPERSEDED = "superseded"  # proposals.result: set aside when someone wrote again before deciding


def supersede(db: sqlite3.Connection, thread_id: str, user_id: str) -> list[dict[str, Any]]:
    """Someone wrote again in a thread with proposals still waiting: those are set aside (declined,
    result SUPERSEDED), the way a new message moves past them. Proposals that are another person's
    own to decide (a view change) stay theirs. Inside the caller's transaction; returns their views."""
    rows = db.execute("SELECT id FROM proposals WHERE thread_id = ? AND status = 'pending' "
                      "AND (owner_user_id IS NULL OR owner_user_id = ?)", (thread_id, user_id)).fetchall()
    for r in rows:
        db.execute("UPDATE proposals SET status = 'declined', decided_by = ?, decided_at = ?, result = ? "
                   "WHERE id = ? AND status = 'pending'", (user_id, now(), SUPERSEDED, r["id"]))
    return [view(db.execute("SELECT * FROM proposals WHERE id = ?", (r["id"],)).fetchone()) for r in rows]


def decide(db: sqlite3.Connection, proposal_id: Any, user_id: str, *, accept: bool) -> dict[str, Any]:
    return decide_with_note(db, proposal_id, user_id, accept=accept)[0]


def decide_with_note(db: sqlite3.Connection, proposal_id: Any, user_id: str, *,
                     accept: bool) -> tuple[dict[str, Any], str | None]:
    """``decide``, plus the id of the log note it posted (if any), for the live event."""
    row = get(db, proposal_id, user_id)
    if row["owner_user_id"] is not None and row["owner_user_id"] != user_id:
        raise AccessError(f"this is for {get_user(db, row['owner_user_id']).display_name} to decide")
    if row["status"] != "pending":
        raise ProposalError(f"this proposal was already {row['status']}")
    thread = conversation.get_thread(db, row["thread_id"], user_id)
    if not accept:
        with transaction(db):
            _claim(db, row["id"], "declined", user_id)
        return view(db.execute("SELECT * FROM proposals WHERE id = ?", (row["id"],)).fetchone()), None

    payload = json.loads(row["payload_json"])
    sid = row["space_id"]
    status, result, note_id = "accepted", None, None
    try:
        with transaction(db):
            # Claimed before it's applied, under the write lock: of two overlapping accepts, one applies.
            _claim(db, row["id"], "accepted", user_id)
            note_for = _note_audience(db, row, thread)
            if row["kind"] == "set_category":
                scope = scope_for(db, Audience.of_row(thread))
                n = planning.set_category(db, scope, user_id, payload["transaction_ids"], payload["category_id"],
                                          source="agent")
                result = f"{n} updated"
            elif row["kind"] == "exclude":
                scope = scope_for(db, Audience.of_row(thread))
                n = piggy_banks.set_excluded(db, scope, user_id, payload["transaction_ids"], payload["exclude"])
                result = f"{n} updated"
            elif row["kind"] == "add_rule":
                planning.add_rule(db, sid, user_id, match_kind=payload["match_kind"],
                                  match_value=payload["match_value"], category_id=payload["category_id"])
            elif row["kind"] == "piggy_banks":
                items = piggy_banks.clean(db, sid, payload["items"], [i["amount_minor"] for i in payload["items"]])
                piggy_banks.save(db, sid, user_id, items, payload["start_month"], in_order=bool(payload.get("in_order")))
            elif row["kind"] == "piggy_move":
                piggy_banks.move(db, sid, user_id, month=payload["month"], from_id=payload["from_id"],
                                 to_id=payload["to_id"], amount_minor=payload["amount_minor"])
            elif row["kind"] == "remove_piggy_bank":
                piggy_banks.remove(db, sid, user_id, payload["piggy_bank_id"], payload["month"])
            elif row["kind"] == "goal":  # checked again under the thread's scope: still visible, still theirs
                scope = scope_for(db, Audience.of_row(thread))
                today = piggy_views.space_today(db, sid)
                spec = goals.clean(db, scope, payload, today)
                goals.save(db, sid, user_id, spec, today, via=f"proposal:{row['id']}")
            elif row["kind"] == "adjustments":  # all or nothing, checked again under the thread's scope
                adjustments.apply(db, scope_for(db, Audience.of_row(thread)), user_id, row["id"], payload["changes"],
                                  piggy_views.space_today(db, sid))
            elif row["kind"] == "funding_order":  # checked again under the thread's scope
                rows = goals.clean_order(db, scope_for(db, Audience.of_row(thread)), payload["goal_ids"])
                goals.save_order(db, sid, user_id, rows)
            elif row["kind"] == "expected_money":  # checked again against this thread's forecast
                aud = Audience.of_row(thread)
                today = piggy_views.space_today(db, sid)
                f = forecast.forecast(db, scope_for(db, aud), today)
                expected.create(db, aud, user_id, expected.clean(payload, f["paychecks"] if f else [], today))
            elif row["kind"] == "card_payment_day":  # the card must still be visible in this thread
                if not scope_for(db, Audience.of_row(thread)).allows(payload["account_id"]):
                    raise AccessError("that card isn't here anymore")
                if payload["day"]:
                    db.execute("INSERT INTO card_payment_days (account_id, space_id, pay_day, created_by, created_at) "
                               "VALUES (?, ?, ?, ?, ?) ON CONFLICT (account_id) DO UPDATE SET pay_day = excluded.pay_day, "
                               "created_by = excluded.created_by, created_at = excluded.created_at",
                               (payload["account_id"], sid, payload["day"], user_id, now()))
                else:
                    db.execute("DELETE FROM card_payment_days WHERE account_id = ?", (payload["account_id"],))
            elif row["kind"] == "remove_expected_money":
                expected.remove(db, Audience.of_row(thread), user_id, payload["expected_id"])
            elif row["kind"] == "remove_goal":
                goals.remove(db, scope_for(db, Audience.of_row(thread)), user_id, payload["goal_id"],
                             piggy_views.space_today(db, sid))
            elif row["kind"] == "my_view":  # personal: only its owner gets here (checked above)
                piggy_views.save(db, sid, row["owner_user_id"], payload)
            elif row["kind"] == "automation":  # for the thread's audience: private stays private
                automations.create(db, Audience.of_row(thread), user_id, automations.clean(payload))
            elif row["kind"] == "remove_automation":
                automations.remove(db, Audience.of_row(thread), user_id, payload["automation_id"])
            else:  # 'set_budget' from before piggy banks
                raise AccessError("budgets are piggy banks now; ask Piglet again")
            if result is not None:
                db.execute("UPDATE proposals SET result = ? WHERE id = ?", (result, row["id"]))
            if note_for is not None:
                who = get_user(db, user_id).display_name
                card = payload.get("card")  # the app draws it; the text is for everything else
                # A goal's note names its account, so it goes when the bank does (purge.py).
                about = {"account_id": payload["account_id"]} if payload.get("account_id") else {}
                if payload.get("extra_account_ids"):  # a plan's other cards: it goes when any of them does
                    about["account_ids"] = payload["extra_account_ids"]
                note_id = conversation.add_log_entry(
                    db, note_for, kind="piglet_note", author_kind="system", label=row["kind"],
                    text=f"{who} accepted: {_markdown(row['summary'])}",
                    # accepted_by_id: the app doesn't count your own decision as news for you
                    payload={"card": card, "accepted_by": who, "accepted_by_id": user_id, **about} if card
                    else {"accepted_by_id": user_id, **about})
    except (AccessError, piggy_banks.PiggyBankError, automations.AutomationError, piggy_views.ViewError,
            goals.GoalError, expected.ExpectedError) as e:  # e.g. the category was archived since
        status, result = "failed", str(e)
        with transaction(db):  # the claim rolled back with the rest
            db.execute("UPDATE proposals SET status = 'failed', decided_by = ?, decided_at = ?, result = ? "
                       "WHERE id = ? AND status = 'pending'", (user_id, now(), result, row["id"]))
    out = view(db.execute("SELECT * FROM proposals WHERE id = ?", (row["id"],)).fetchone())
    if status == "failed":
        raise ProposalError(f"couldn't apply it: {result}")
    return out, note_id


def _claim(db: sqlite3.Connection, proposal_id: str, status: str, user_id: str) -> None:
    """Mark a pending proposal decided, inside the caller's transaction. Someone else may have
    decided it since it was read; then this one changes nothing."""
    cur = db.execute("UPDATE proposals SET status = ?, decided_by = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
                     (status, user_id, now(), proposal_id))
    if cur.rowcount == 0:
        done = db.execute("SELECT status FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        raise ProposalError(f"this proposal was already {done['status'] if done else 'removed'}")


def _note_audience(db: sqlite3.Connection, row: sqlite3.Row, thread: sqlite3.Row) -> Audience | None:
    """Who the "X accepted: ..." note goes to (None: no note; recategorizing is visible where it
    happened, and a view change is personal).

    The rule: a note goes to the people the change is about, and never says more than they can
    already see. So it goes no wider than the thread it was decided in, except when the change is
    to something shared that the summary describes only from that shared thing itself:
    * a goal (or stopping one, or a funding order) goes to the goal's audience: the space for a goal on a shared account
      or the shared pool, else only its person (``_goal_audience``); adjustments likewise (they're
      never a mix of private and shared things: adjustments.clean).
    * piggy banks (save, move, remove) are the space's budget, which every member sees with the
      same numbers, and their summaries are built from those piggy banks: the space hears of them.
    * removing a shared automation stops a post everyone gets, and its summary is the automation's
      own title and schedule: the space hears of it, even when it was removed in a private thread.
    * anything else from a private thread stays with that person: a new automation there is theirs,
      and a rule's match text can come from their private account (rules aren't listed anywhere else).
    """
    kind, thread_aud = row["kind"], Audience.of_row(thread)
    if kind in ("set_category", "exclude", "my_view"):  # a view is one person's own: no note
        return None
    if kind in ("piggy_banks", "piggy_move", "remove_piggy_bank"):
        return Audience(row["space_id"])
    if kind in ("goal", "remove_goal"):
        return _goal_audience(db, row, thread_aud)
    if kind == "funding_order":  # the goals' audience (never mixed: goals.clean_order)
        first = db.execute("SELECT * FROM piggy_banks WHERE id = ? AND space_id = ?",
                           (json.loads(row["payload_json"])["goal_ids"][0], row["space_id"])).fetchone()
        return goals.audience_of(db, first) if first is not None else thread_aud
    if kind == "adjustments":  # a person's private goals: them; else the space's goals and piggy banks
        return adjustments.note_audience(db, row["space_id"], json.loads(row["payload_json"])["changes"])
    if kind == "remove_automation":
        try:
            auto = automations.get(db, thread_aud, json.loads(row["payload_json"])["automation_id"])
        except automations.AutomationError:
            return thread_aud  # gone already; applying it fails below
        return automations.audience_of(auto)
    return thread_aud


def _goal_audience(db: sqlite3.Connection, row: sqlite3.Row, thread_aud: Audience) -> Audience | None:
    """A goal's note goes to the goal's audience: the space for a goal on a shared account (like
    piggy banks, whichever conversation it was decided in), else only its person. Never wider than
    who can see the account now; nobody when nobody can."""
    payload = json.loads(row["payload_json"])
    goal = (db.execute("SELECT * FROM piggy_banks WHERE id = ? AND space_id = ?",
                       (payload.get("goal_id"), row["space_id"])).fetchone() if payload.get("goal_id") else None)
    if goal is not None:
        return goals.audience_of(db, goal)
    if payload.get("kind") == "save" and not payload.get("account_id"):  # a new pool goal
        return Audience(row["space_id"]) if payload.get("pool") != "personal" else thread_aud
    acct = db.execute("SELECT visibility, visibility_owner_id, hidden FROM accounts WHERE id = ? AND space_id = ?",
                      (payload.get("account_id"), row["space_id"])).fetchone()
    if acct is None or acct["hidden"]:
        return None
    return Audience(row["space_id"]) if acct["visibility"] == "shared" else Audience(row["space_id"], acct["visibility_owner_id"])


def _markdown(summary: str) -> str:
    """Log entries are markdown: a multi-line summary's "• " lines become a list."""
    head, *lines = summary.split("\n")
    return head if not lines else head + "\n\n" + "\n".join("- " + ln.removeprefix("• ") for ln in lines)
