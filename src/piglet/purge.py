"""Leaving a space, removing someone from one, and deleting one.

These delete data rather than hide it (see docs/plans/data-model.md, "Spaces"):

* **Leaving or being removed** removes the person's connections in that space (the Plaid
  Item is removed, then its accounts, transactions and sync history are deleted), their
  private threads (with the files attached in them), files they uploaded but never sent,
  private log entries, private memories, how they viewed the piggy banks there,
  every goal measured on their banks (goals.py; a goal goes with its account whenever a bank is
  disconnected), and their private goals with their set-aside history. Disconnecting accounts that
  a pool goal draws on leaves the goal (its pool may now be short). Their messages in shared
  threads stay, under their name, with any files attached to them, and so do their set-asides
  for the space's goals.
* **Deleting a space** does that for everyone and then removes the space itself. A demo
  space's stand-in partner (demo.py) is deleted with it.
* **Deleting an account** leaves every space (deleting the ones where the person is alone),
  then deletes what's left about them (sessions, passkeys, push addresses, profile, pay schedule) and
  anonymizes the user row, which shared messages still point at.

Attached files (attachments.py) go with their rows: the rows in the transaction, then the files
on disk that no row points at any more (``attachments.prune``), after it commits.

Plaid calls happen first and outside the database transaction. A failed ``/item/remove``
is logged and the local data is deleted anyway: the access token goes with it, so Piglet
can never read that Item again.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import attachments, goals, recurring
from .crypto import CredentialBox
from .db import now, transaction
from .logs import log_event
from .providers.base import BankProvider, ProviderError
from .spaces import (
    AccessError, _owner_count, audit, check_removal, is_demo, member_roles, require_owner, spaces_for,
)

logger = logging.getLogger(__name__)


def _ids(values: Iterable[str]) -> str:
    return json.dumps(sorted(set(values)))


_IN = "IN (SELECT value FROM json_each(?))"


def _remove_items(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox,
                  connection_ids: list[str]) -> None:
    for row in db.execute(f"SELECT id, provider, credential_enc, status FROM connections WHERE id {_IN}",
                          (_ids(connection_ids),)).fetchall():
        if row["status"] == "disconnected" or row["provider"] == "demo" or not row["credential_enc"]:
            continue  # a demo's made-up banks have nothing at Plaid
        try:
            provider.remove(box.open(row["credential_enc"]))
        except ProviderError as e:
            log_event(logger, logging.WARNING, "provider_remove_failed", connection_id=row["id"],
                      exc=type(e).__name__)


def delete_connections(db: sqlite3.Connection, connection_ids: list[str], *, redact: bool = True) -> None:
    """Delete banks and their data. ``redact=False`` skips rewriting copies of it elsewhere in the
    space (alerts, summaries, tables in messages): only for delete_space, which deletes those too."""
    conns = _ids(connection_ids)
    accts = _ids(r["id"] for r in db.execute(f"SELECT id FROM accounts WHERE connection_id {_IN}", (conns,)))
    if redact:
        _redact_copies(db, _Gone.load(db, conns, accts))
    # Goals measured on these accounts go with them (their progress is the bank's data): their
    # versions, everyone's order and view rows, alerts about them and their at-most-once keys.
    # Goals measured on any of these accounts (a card plan with several cards included).
    goals.delete(db, [r["id"] for r in db.execute(
        f"SELECT id FROM piggy_banks WHERE account_id {_IN} OR id IN (SELECT piggy_bank_id FROM goal_accounts "
        f"WHERE account_id {_IN})", (accts, accts))])
    txns = f"(SELECT id FROM transactions WHERE account_id {_IN})"
    # Transfers paired with a transaction that's going away become ordinary transactions again.
    db.execute(f"UPDATE transactions SET is_transfer = 0, transfer_pair_id = NULL "
               f"WHERE transfer_pair_id IN {txns} AND account_id NOT {_IN}", (accts, accts))
    db.execute(f"UPDATE transactions SET transfer_pair_id = NULL WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM transaction_splits WHERE transaction_id IN {txns}", (accts,))
    db.execute(f"DELETE FROM transactions WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM recurring_series WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM balance_snapshots WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM holdings WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM liabilities WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM card_statements WHERE account_id {_IN}", (accts,))
    db.execute(f"DELETE FROM card_payment_days WHERE account_id {_IN}", (accts,))
    db.execute("DELETE FROM securities WHERE id NOT IN (SELECT security_id FROM holdings)")
    db.execute(f"DELETE FROM accounts WHERE id {_IN}", (accts,))
    db.execute(f"DELETE FROM sync_runs WHERE connection_id {_IN}", (conns,))
    db.execute(f"UPDATE webhook_events SET connection_id = NULL WHERE connection_id {_IN}", (conns,))
    db.execute(f"DELETE FROM connections WHERE id {_IN}", (conns,))


# ------------------------------------------------- copies of a deleted bank's data --
#
# Alerts and the cards Piglet showed (tables, charts, lookups) copy a bank's transactions,
# merchants, amounts and account masks. When the bank goes, so do they, in the same transaction:
# alerts about it are deleted, and rows from it are taken out of stored cards. Totals over
# categories or months (a spending chart by category, a monthly recap) stay: they describe the
# space's spending as a whole and can't be split back into transactions. Rows that name the bank's
# merchants, accounts or the person who linked it go, even when other banks fed them too. What
# people and Piglet wrote in their own words stays until the conversation is deleted.

REDACTED_RESULT = "Removed: this included data from a bank that was disconnected."
_ID_IN = re.compile(r"\b(?:txn|rec|acct|conn)_[0-9A-HJKMNP-TV-Z]{26}\b")
_BANK_ALERT_KEYS = {"large", "sort", "recurring_new", "recurring_price", "aftercancel", "reconnect"}  # proactive.py
_JSON_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


@dataclass
class _Gone:
    space_ids: set[str]
    ids: set[str]           # connections, accounts, transactions and recurring series
    txns: set[str]
    series: set[str]
    accounts: set[str]      # "Card ••1234", as cards and lookups label accounts
    merchants: set[str]
    owners: set[str]        # display names of the people who linked them

    @classmethod
    def load(cls, db: sqlite3.Connection, conns: str, accts: str) -> _Gone:
        q = lambda sql: [tuple(r) for r in db.execute(sql, (accts,))]  # noqa: E731
        txns = {r[0] for r in q(f"SELECT id FROM transactions WHERE account_id {_IN}")}
        series = {r[0] for r in q(f"SELECT id FROM recurring_series WHERE account_id {_IN}")}
        rows = db.execute(f"SELECT a.id, a.space_id, a.name || COALESCE(' ••' || a.mask, '') AS label "
                          f"FROM accounts a WHERE a.id {_IN}", (accts,)).fetchall()
        merchants = {r[0] for r in q(f"SELECT DISTINCT COALESCE(merchant_name, raw_description) FROM transactions "
                                     f"WHERE account_id {_IN}") if r[0]}
        merchants |= {r[0] for r in q(f"SELECT DISTINCT merchant_name FROM recurring_series WHERE account_id {_IN}")
                      if r[0]}
        cs = db.execute(f"SELECT c.id, c.space_id, u.display_name FROM connections c "
                        f"JOIN users u ON u.id = c.owner_user_id WHERE c.id {_IN}", (conns,)).fetchall()
        return cls(space_ids={r["space_id"] for r in rows} | {r["space_id"] for r in cs},
                   ids=txns | series | {r["id"] for r in rows} | {r["id"] for r in cs},
                   txns=txns, series=series, accounts={r["label"] for r in rows}, merchants=merchants,
                   owners={r["display_name"] for r in cs})

    def mentioned_in(self, text: str) -> bool:
        if not self.ids.isdisjoint(_ID_IN.findall(text)):
            return True
        names = self.accounts | self.merchants
        for m in _JSON_STRING.findall(text):
            try:
                if json.loads(f'"{m}"') in names:
                    return True
            except ValueError:
                continue
        return False


def _redact_card(card: dict[str, Any], gone: _Gone) -> bool:
    rows = card.get("rows")
    if not isinstance(rows, list):
        return False
    kind = card.get("type")
    if kind == "transactions":
        keep = [r for r in rows if r.get("id") not in gone.txns]
        title = str(card.get("title", ""))
        for label in gone.accounts:  # "Dining on Card ••1234 · September"
            title = title.replace(f" on {label}", "")
        changed = title != card.get("title")
        card["title"] = title
    elif kind == "recurring":
        keep = [r for r in rows if r.get("id") not in gone.series]
        card["monthlyMinor"] = card.get("monthlyMinor", 0) - sum(
            recurring.monthly_minor(r.get("cadence", ""), r.get("amountMinor") or 0) for r in rows
            if r.get("id") in gone.series and not r.get("stale") and not r.get("paidBack")
            and r.get("currency") == card.get("currency"))
        changed = False
    elif kind == "spending":
        names = {"account": gone.accounts, "merchant": gone.merchants, "member": gone.owners}.get(
            str(card.get("groupBy")), set())
        keep = [r for r in rows if r.get("label") not in names]
        changed = False
    else:
        return False
    card["rows"] = keep
    return changed or len(keep) != len(rows)


def _redact_parts(parts: list[dict[str, Any]], gone: _Gone, summaries: dict[str, str]) -> bool:
    changed = False
    for p in parts:
        if p.get("type") == "display" and isinstance(p.get("card"), dict):
            changed |= _redact_card(p["card"], gone)
        elif p.get("type") == "tool_call" and p.get("result") not in (None, REDACTED_RESULT):
            r = p["result"]
            text = r["preview"] if isinstance(r, dict) and r.get("_truncated") else json.dumps(r)
            if gone.mentioned_in(str(text)):
                p["result"] = REDACTED_RESULT
                changed = True
        elif p.get("type") == "proposal" and p.get("proposalId") in summaries:
            p["summary"] = summaries[p["proposalId"]]
            changed = True
    return changed


def _redact_copies(db: sqlite3.Connection, gone: _Gone) -> None:
    if not gone.ids:
        return
    spaces = _ids(gone.space_ids)
    txns, series, bank = _ids(gone.txns), _ids(gone.series), _ids(gone.ids)
    # Alerts written from the bank's data: large charges, "which piggy bank?", new or changed
    # recurring charges, charged after cancelling, reconnect.
    doomed = [r["id"] for r in db.execute(
        f"""SELECT id FROM log_entries WHERE space_id {_IN} AND payload_json IS NOT NULL AND (
               json_extract(payload_json, '$.transaction_id') {_IN}
               OR json_extract(payload_json, '$.sort.transaction_id') {_IN}
               OR json_extract(payload_json, '$.recurring_series_id') {_IN}
               OR json_extract(payload_json, '$.series_id') {_IN}
               OR json_extract(payload_json, '$.connection_id') {_IN}
               OR json_extract(payload_json, '$.account_id') {_IN}
               OR EXISTS (SELECT 1 FROM json_each(log_entries.payload_json, '$.account_ids') WHERE value {_IN}))""",
        (spaces, txns, txns, series, series, bank, bank, bank))]
    db.execute(f"UPDATE threads SET seed_log_entry_id = NULL WHERE seed_log_entry_id {_IN}", (_ids(doomed),))
    db.execute(f"DELETE FROM log_entries WHERE id {_IN}", (_ids(doomed),))
    # Their at-most-once keys hold the bank's account, series and transaction ids.
    for r in db.execute(f"SELECT space_id, key FROM alerts_sent WHERE space_id {_IN}", (spaces,)).fetchall():
        kind, _, rest = r["key"].partition(":")
        if kind in _BANK_ALERT_KEYS and rest.split(":")[0] in gone.ids:
            db.execute("DELETE FROM alerts_sent WHERE space_id = ? AND key = ?", (r["space_id"], r["key"]))
    # A proposal to leave one purchase out names it ("Leave $40.00 at Shop on 2026-10-01 out of
    # piggy banks"): its summary and the card showing it (accepting one posts no note).
    summaries: dict[str, str] = {}
    for p in db.execute(f"SELECT id, space_id, summary, payload_json FROM proposals WHERE space_id {_IN} "
                        f"AND kind = 'exclude'", (spaces,)).fetchall():
        payload = json.loads(p["payload_json"])
        ids = payload.get("transaction_ids") or []
        if len(ids) == 1 and ids[0] in gone.txns:
            new = ("Leave a purchase from a disconnected bank out of piggy banks" if payload.get("exclude")
                   else "Count a purchase from a disconnected bank in piggy banks again")
            summaries[p["id"]] = new
            db.execute("UPDATE proposals SET summary = ? WHERE id = ?", (new, p["id"]))
    # A goal's proposal names its account and balance ("Save $3,000 for Lisbon in Savings ••1234,
    # counting from today's $500"); stopping one names the goal and account.
    doomed_goals = {r["id"] for r in db.execute(
        f"SELECT id FROM piggy_banks WHERE account_id {_IN} OR id IN (SELECT piggy_bank_id FROM goal_accounts "
        f"WHERE account_id {_IN})", (bank, bank))}
    for p in db.execute(f"SELECT id, kind, payload_json FROM proposals WHERE space_id {_IN} "
                        f"AND kind IN ('goal', 'remove_goal')", (spaces,)).fetchall():
        payload = json.loads(p["payload_json"])
        if (payload.get("account_id") in gone.ids or payload.get("goal_id") in doomed_goals
                or set(payload.get("extra_account_ids") or []) & gone.ids):
            new = ("A goal on a bank that was disconnected" if p["kind"] == "goal"
                   else "Stop a goal on a bank that was disconnected")
            summaries[p["id"]] = new
            db.execute("UPDATE proposals SET summary = ? WHERE id = ?", (new, p["id"]))
    # Tables, charts and lookups stored with Piglet's messages and its log posts (weekly summaries).
    for table, owner in (("messages", f"thread_id IN (SELECT id FROM threads WHERE space_id {_IN})"),
                         ("log_entries", f"space_id {_IN}")):
        for r in db.execute(f"SELECT id, parts_json FROM {table} WHERE parts_json IS NOT NULL AND {owner}",
                            (spaces,)).fetchall():
            parts = json.loads(r["parts_json"])
            if isinstance(parts, list) and _redact_parts(parts, gone, summaries):
                db.execute(f"UPDATE {table} SET parts_json = ? WHERE id = ?", (json.dumps(parts), r["id"]))


def deletable_thread(db: sqlite3.Connection, space_id: str, actor_id: str, thread_id: str) -> sqlite3.Row:
    """The thread, if ``actor_id`` may delete it (else AccessError): a private one only by its
    owner (nobody else can see it); a shared one by whoever started it or an owner of the space."""
    row = db.execute("SELECT * FROM threads WHERE id = ? AND space_id = ?", (thread_id, space_id)).fetchone()
    if row is None or (row["audience"] == "private" and row["audience_user_id"] != actor_id):
        raise AccessError("conversation not found")
    roles = member_roles(db, space_id)
    if actor_id not in roles:
        raise AccessError("conversation not found")
    if row["audience"] == "shared" and row["created_by"] != actor_id and roles[actor_id] != "owner":
        raise AccessError("only the person who started it or an owner can delete this conversation")
    return row


def delete_thread(db: sqlite3.Connection, space_id: str, actor_id: str, thread_id: str) -> sqlite3.Row:
    """Delete a conversation and everything in it (who may: ``deletable_thread``). Changes it led
    to (accepted proposals) stay, and their notes in the log lose the link. Returns the deleted row."""
    row = deletable_thread(db, space_id, actor_id, thread_id)
    with transaction(db):
        _delete_threads(db, [row["id"]])
        audit(db, space_id, actor_id, "thread_deleted", thread_id=row["id"], shared=row["audience"] == "shared")
    attachments.prune(db, space_id)
    return row


def _delete_threads(db: sqlite3.Connection, thread_ids: list[str]) -> None:
    threads = _ids(thread_ids)
    msgs = f"(SELECT id FROM messages WHERE thread_id {_IN})"
    db.execute(f"DELETE FROM attachments WHERE thread_id {_IN}", (threads,))  # files: attachments.prune
    db.execute(f"DELETE FROM proposals WHERE thread_id {_IN}", (threads,))
    db.execute(f"UPDATE memories SET source_message_id = NULL WHERE source_message_id IN {msgs}", (threads,))
    db.execute(f"DELETE FROM messages WHERE thread_id {_IN}", (threads,))
    db.execute(f"DELETE FROM log_entries WHERE thread_id {_IN} AND kind = 'thread_card'", (threads,))
    db.execute(f"UPDATE log_entries SET thread_id = NULL WHERE thread_id {_IN}", (threads,))
    db.execute(f"DELETE FROM read_cursors WHERE target {_IN}", (threads,))
    db.execute(f"DELETE FROM threads WHERE id {_IN}", (threads,))


def _member_connections(db: sqlite3.Connection, space_id: str, user_id: str) -> list[str]:
    return [r["id"] for r in db.execute("SELECT id FROM connections WHERE space_id = ? AND owner_user_id = ?",
                                        (space_id, user_id))]


def _delete_member_data(db: sqlite3.Connection, space_id: str, user_id: str) -> None:
    delete_connections(db, _member_connections(db, space_id, user_id))
    private = [r["id"] for r in db.execute("SELECT id FROM threads WHERE space_id = ? AND audience = 'private' "
                                           "AND audience_user_id = ?", (space_id, user_id))]
    _delete_threads(db, private)
    db.execute("DELETE FROM attachments WHERE space_id = ? AND uploaded_by = ? AND message_id IS NULL",
               (space_id, user_id))  # uploads they never sent
    db.execute("DELETE FROM log_entries WHERE space_id = ? AND audience = 'private' AND audience_user_id = ?",
               (space_id, user_id))
    db.execute("DELETE FROM automations WHERE space_id = ? AND audience = 'private' AND audience_user_id = ?",
               (space_id, user_id))
    db.execute("DELETE FROM memories WHERE space_id = ? AND audience = 'private' AND audience_user_id = ?",
               (space_id, user_id))
    db.execute("DELETE FROM expected_money WHERE space_id = ? AND audience = 'private' AND audience_user_id = ?",
               (space_id, user_id))
    # Their private goals: account goals already went with their banks above; this takes their
    # private pool goals and those goals' set-aside history (goals.delete).
    goals.delete(db, [r["id"] for r in db.execute("SELECT id FROM piggy_banks WHERE space_id = ? "
                                                  "AND audience_user_id = ?", (space_id, user_id))])
    # How they viewed and ordered the piggy banks here (piggy_views.py); the budget itself is the space's.
    db.execute("DELETE FROM piggy_bank_views WHERE space_id = ? AND user_id = ?", (space_id, user_id))
    db.execute("DELETE FROM piggy_bank_order WHERE space_id = ? AND user_id = ?", (space_id, user_id))
    # Invites they sent that nobody has answered end with their membership: whoever stays decides
    # who joins from now on.
    db.execute("UPDATE invites SET revoked_at = ? WHERE space_id = ? AND invited_by = ? AND accepted_at IS NULL "
               "AND declined_at IS NULL AND revoked_at IS NULL", (now(), space_id, user_id))
    db.execute("DELETE FROM memberships WHERE space_id = ? AND user_id = ?", (space_id, user_id))
    db.execute("UPDATE user_profiles SET last_space_id = NULL WHERE user_id = ? AND last_space_id = ?",
               (user_id, space_id))


def what_leaving_removes(db: sqlite3.Connection, space_id: str, user_id: str) -> dict[str, object]:
    """For the confirmation: the banks and private conversations that go with this person."""
    banks = [r["institution_name"] for r in db.execute(
        "SELECT institution_name FROM connections WHERE space_id = ? AND owner_user_id = ? "
        "AND status != 'disconnected' ORDER BY created_at", (space_id, user_id))]
    threads = db.execute("SELECT count(*) FROM threads WHERE space_id = ? AND audience = 'private' "
                         "AND audience_user_id = ?", (space_id, user_id)).fetchone()[0]
    return {"banks": banks, "private_threads": threads}


def remove_member(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox, space_id: str,
                  actor_id: str, target_id: str) -> None:
    """Leave (actor == target) or remove someone else. Permissions are in ``spaces.check_removal``."""
    check_removal(db, space_id, actor_id, target_id)
    _remove_items(db, provider, box, _member_connections(db, space_id, target_id))
    with transaction(db):
        check_removal(db, space_id, actor_id, target_id)  # still true after the network calls
        _delete_member_data(db, space_id, target_id)
        audit(db, space_id, actor_id, "member_left" if actor_id == target_id else "member_removed",
              user_id=target_id)
    attachments.prune(db, space_id)
    log_event(logger, logging.INFO, "space_member_removed", space_id=space_id, user_id=target_id,
              by_self=actor_id == target_id)


def delete_space(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox, space_id: str,
                 actor_id: str) -> None:
    require_owner(db, space_id, actor_id, "delete it")
    conns = [r["id"] for r in db.execute("SELECT id FROM connections WHERE space_id = ?", (space_id,))]
    _remove_items(db, provider, box, conns)
    with transaction(db):
        _delete_space_data(db, space_id, conns)
    attachments.prune(db, space_id)
    log_event(logger, logging.INFO, "space_deleted", space_id=space_id)


def delete_demo(db: sqlite3.Connection, space_id: str, *, reason: str) -> None:
    """Delete a demo space (reset, or unused for 30 days: retention.sweep). A demo only ever has
    made-up banks (connecting a real one is refused), so there's nothing to remove at Plaid; a
    space with any other bank is refused here rather than leave a Plaid Item behind."""
    with transaction(db):
        row = db.execute("SELECT kind FROM spaces WHERE id = ?", (space_id,)).fetchone()
        if row is None or row["kind"] != "demo":
            raise AccessError("demo not found")
        conns = db.execute("SELECT id, provider FROM connections WHERE space_id = ?", (space_id,)).fetchall()
        if any(c["provider"] != "demo" for c in conns):
            raise AccessError("this demo has a real bank; delete it from the app")
        _delete_space_data(db, space_id, [c["id"] for c in conns])
    attachments.prune(db, space_id)
    log_event(logger, logging.INFO, "demo_deleted", space_id=space_id, reason=reason)


def _delete_space_data(db: sqlite3.Connection, space_id: str, conns: list[str]) -> None:
    """Everything in the space, the space itself, and a demo's stand-in partner. In a transaction."""
    if db.execute("SELECT 1 FROM spaces WHERE id = ?", (space_id,)).fetchone() is None:
        raise AccessError("space not found")
    # A demo's pretend partner exists only for it (and is in no other space).
    stand_ins = [r["id"] for r in db.execute(
        "SELECT u.id FROM users u JOIN memberships m ON m.user_id = u.id WHERE m.space_id = ? AND u.stand_in = 1 "
        "AND NOT EXISTS (SELECT 1 FROM memberships o WHERE o.user_id = u.id AND o.space_id != ?)",
        (space_id, space_id))]
    delete_connections(db, conns, redact=False)  # everything it would redact goes below
    _delete_threads(db, [r["id"] for r in db.execute("SELECT id FROM threads WHERE space_id = ?",
                                                     (space_id,))])
    for table in ("attachments", "transaction_splits", "goal_accounts", "piggy_bank_views", "piggy_bank_order", "piggy_bank_moves", "piggy_bank_categories", "piggy_bank_amounts",
                  "goal_events", "piggy_banks",
                  "log_entries", "memories", "expected_money", "categorization_rules",
                  "recurring_series", "automations", "invites", "audit_events", "alerts_sent", "memberships"):
        db.execute(f"DELETE FROM {table} WHERE space_id = ?", (space_id,))
    db.execute("UPDATE categories SET parent_id = NULL WHERE space_id = ?", (space_id,))
    db.execute("DELETE FROM categories WHERE space_id = ?", (space_id,))
    db.execute("UPDATE user_profiles SET last_space_id = NULL WHERE last_space_id = ?", (space_id,))
    db.execute("DELETE FROM spaces WHERE id = ?", (space_id,))
    for table in ("read_cursors", "usage_daily", "user_profiles", "push_subscriptions", "web_sessions", "passkeys",
                  "pay_schedules"):
        db.execute(f"DELETE FROM {table} WHERE user_id {_IN}", (_ids(stand_ins),))
    db.execute(f"DELETE FROM users WHERE id {_IN} AND stand_in = 1", (_ids(stand_ins),))


FORMER_MEMBER = "Former member"


def account_deletion_plan(db: sqlite3.Connection, user_id: str) -> list[dict[str, object]]:
    """Per space: 'delete' (you're the only one in it, or it's your demo), 'leave', or 'blocked'
    (you're its only owner and others are in it: make someone else an owner first)."""
    plan = []
    for sid in spaces_for(db, user_id):
        roles = member_roles(db, sid)
        action = ("delete" if len(roles) == 1 or is_demo(db, sid)
                  else "blocked" if roles[user_id] == "owner" and _owner_count(db, sid) == 1 else "leave")
        name = db.execute("SELECT name FROM spaces WHERE id = ?", (sid,)).fetchone()["name"]
        plan.append({"id": sid, "name": name, "action": action, **what_leaving_removes(db, sid, user_id)})
    return plan


def delete_account(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox, user_id: str) -> list[str]:
    """Delete someone's account. Returns the ids of the spaces they were in."""
    plan = account_deletion_plan(db, user_id)
    blocked = [str(p["name"]) for p in plan if p["action"] == "blocked"]
    if blocked:
        raise AccessError(f"make someone else an owner of {', '.join(blocked)} first, or delete it")
    for p in plan:
        if p["action"] == "delete":
            delete_space(db, provider, box, str(p["id"]), user_id)
        else:
            remove_member(db, provider, box, str(p["id"]), user_id, user_id)
    with transaction(db):
        email = db.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()["email"]
        gone = f"deleted+{user_id.lower()}@invalid"
        for table in ("web_sessions", "passkeys", "push_subscriptions", "read_cursors", "usage_daily",
                      "user_profiles", "pay_schedules", "piggy_bank_views", "piggy_bank_order"):
            db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        db.execute("DELETE FROM invites WHERE email = ? AND accepted_at IS NULL", (email,))
        # The operator's grant holds their address too (access.py); signing in again needs a new one.
        db.execute("DELETE FROM access_grants WHERE email = ?", (email,))
        db.execute("UPDATE invites SET email = ? WHERE email = ?", (gone, email))
        db.execute("UPDATE audit_events SET detail_json = replace(detail_json, ?, ?) WHERE instr(detail_json, ?) > 0",
                   (json.dumps(email)[1:-1], gone, json.dumps(email)[1:-1]))
        db.execute("UPDATE users SET email = ?, display_name = ?, google_sub = NULL, github_id = NULL, "
                   "privacy_version = NULL, privacy_accepted_at = NULL, deleted_at = ? WHERE id = ?",
                   (gone, FORMER_MEMBER, now(), user_id))
    log_event(logger, logging.INFO, "account_deleted", user_id=user_id, spaces=len(plan))
    return [str(p["id"]) for p in plan]
