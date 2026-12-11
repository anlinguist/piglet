"""Linking connections and applying provider sync batches to the database.

Invariants:

* **The cursor advances only with the data.** The provider call happens outside the
  database transaction; the batch, the new cursor and the sync_run row commit
  together. A crash in between re-pulls from the old cursor, and upserts make that
  harmless.
* **People's edits survive.** A user's (or an accepted agent) category, note, review
  mark and "leave out of piggy banks" are never overwritten by provider updates, and
  carry over when a pending transaction posts under a new provider id.
* **Recurring charges are re-detected with the data** (``recurring.refresh``), in the
  same transaction, for the synced connection's accounts.
* **Transfers between space accounts don't count twice.** After each batch, new
  posted transactions are paired with an equal and opposite transaction on another
  space account within ``TRANSFER_WINDOW_DAYS``, when both sides are categorized
  as transfers. Requiring both keeps a $500 purchase from pairing with a $500 card
  payment; an unpaired transfer is still excluded from spending by its category.
"""

from __future__ import annotations

import json

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import categories, piggy_banks, purge, recurring, splits
from .crypto import CredentialBox
from .db import now, transaction
from .spaces import AccessError, audit, refuse_in_demo, require_member
from .ids import new_id
from .logs import log_event
from .providers.base import (
    BankProvider, HoldingsBatch, LinkedItem, ProviderAccount, ProviderError, ProviderLiability, ProviderTxn,
    ProviderUnavailable, ReauthRequired, SyncBatch,
)

logger = logging.getLogger(__name__)

TRANSFER_WINDOW_DAYS = 3
# A connection's status_detail while Plaid says consent ends soon (PENDING_EXPIRATION or
# PENDING_DISCONNECT webhooks, sent once). The Item still works, so syncs carry on, but only a
# reconnect (update mode) or LOGIN_REPAIRED clears the warning, never a successful sync.
RECONNECT_SOON = "Reconnect soon to keep this bank syncing."
STICKY_SOURCES = ("user", "agent")
BUDGET_ACCOUNT_TYPES = ("depository", "credit")


@dataclass
class SyncResult:
    connection_id: str
    status: str
    added: int = 0
    modified: int = 0
    removed: int = 0
    transfers_paired: int = 0
    error: str | None = None
    provider_status: str | None = None


# --------------------------------------------------------------------- linking --

@dataclass(frozen=True)
class LinkedAccountHint:
    """An account as Link's onSuccess metadata describes it (name and mask, no numbers)."""
    name: str
    mask: str | None


class AlreadyLinked(ValueError):
    """The bank login Link just returned is already connected in this space."""


def find_duplicate(db: sqlite3.Connection, space_id: str, user_id: str, institution_id: str | None,
                   accounts: list[LinkedAccountHint]) -> str | None:
    """Plaid's duplicate-Item check, run *before* the public token is exchanged so no second
    billed Item is created: same institution as a live connection in this space, and an
    account with the same name and mask. Returns a message for the person, or None.

    Only within a space: the same login in another space is a separate Item on purpose
    (nothing crosses between spaces). The hint comes from the client, so this is a guard
    against accidents, not a security boundary, and it compares only against accounts
    ``user_id`` can already see (shared ones, and their own): otherwise forged hints would
    confirm someone else's private account. A second Item for that is the lesser harm."""
    if not institution_id:
        return None
    wanted = {(a.name, a.mask) for a in accounts if a.mask}
    if not wanted:
        return None
    rows = db.execute(
        "SELECT c.institution_name, a.name, a.mask, u.display_name FROM connections c "
        "JOIN accounts a ON a.connection_id = c.id JOIN users u ON u.id = c.owner_user_id "
        "WHERE c.space_id = ? AND c.institution_id = ? AND c.status != 'disconnected' "
        "AND a.closed_at IS NULL AND (c.owner_user_id = ? OR (a.hidden = 0 AND a.visibility = 'shared'))",
        (space_id, institution_id, user_id)).fetchall()
    for r in rows:
        if (r["name"], r["mask"]) in wanted:
            return (f"{r['institution_name']} ({r['name']} ••{r['mask']}) is already connected in this "
                    f"space by {r['display_name']}. If it stopped updating, use Reconnect in Settings.")
    return None


# What each kind of Link session asks for (providers/plaid.py link_token): banks consent to
# liabilities too, so card and loan terms come with them.
LINK_KINDS = {"banks": ["transactions", "liabilities"], "investments": ["investments"]}


def missing_products(products_json: str | None) -> list[str]:
    """What a bank linked before card and loan details were asked for still lacks. Its linker can
    add them without disconnecting: Link's update mode asks consent for the same Item."""
    have = json.loads(products_json or '["transactions"]')
    return [p for p in LINK_KINDS["banks"] if p not in have] if "transactions" in have else []


def link_connection(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox,
                    space_id: str, user_id: str, public_token: str, *,
                    institution_id: str | None = None,
                    accounts: list[LinkedAccountHint] | None = None, kind: str = "banks") -> str:
    """Exchange Link's public token and store the connection. A login already linked here
    (``find_duplicate``) is refused before the exchange. Re-linking the same Item (Plaid
    returns the same item_id) replaces the credential instead of duplicating."""
    require_member(db, space_id, user_id)
    refuse_in_demo(db, space_id, "connect a real bank")
    duplicate = find_duplicate(db, space_id, user_id, institution_id, accounts or [])
    if duplicate:
        with transaction(db):
            audit(db, space_id, user_id, "connection_duplicate_refused", institution_id=institution_id)
        raise AlreadyLinked(duplicate)
    if kind not in LINK_KINDS:
        raise ValueError("kind must be banks or investments")
    products = json.dumps(LINK_KINDS[kind])
    item = provider.exchange(public_token)
    new_item = True
    try:
        new_item = db.execute("SELECT 1 FROM connections WHERE provider = ? AND provider_item_id = ?",
                              (provider.name, item.item_id)).fetchone() is None
        sealed = box.seal(item.access_token)
        conn_id = _store_link(db, provider, space_id, user_id, item, sealed, products)
    except Exception:
        # Nothing will hold this token, so the new (billed) Item would be unreachable forever.
        # An Item a connection already tracks (here or, rarely, in another space) stays.
        if new_item:
            try:
                provider.remove(item.access_token)
            except Exception as e:
                log_event(logger, logging.WARNING, "provider_remove_failed", item_id=item.item_id,
                          exc=type(e).__name__)
        raise
    return conn_id


def _store_link(db: sqlite3.Connection, provider: BankProvider, space_id: str, user_id: str,
                item: LinkedItem, sealed: bytes, products: str) -> str:
    with transaction(db):
        existing = db.execute("SELECT id, space_id FROM connections WHERE provider = ? AND provider_item_id = ?",
                              (provider.name, item.item_id)).fetchone()
        if existing:
            if existing["space_id"] != space_id:
                raise AccessError("this bank login is already linked to another space")
            db.execute("UPDATE connections SET credential_enc = ?, status = 'ok', status_detail = NULL, products = ? "
                       "WHERE id = ?", (sealed, products, existing["id"]))
            conn_id = existing["id"]
        else:
            conn_id = new_id("conn")
            db.execute(
                "INSERT INTO connections (id, space_id, owner_user_id, provider, provider_item_id, "
                "institution_id, institution_name, credential_enc, products, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (conn_id, space_id, user_id, provider.name, item.item_id, item.institution_id,
                 item.institution_name, sealed, products, now()),
            )
        audit(db, space_id, user_id, "connection_linked", connection_id=conn_id,
              institution=item.institution_name)
    return conn_id


def disconnect(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox,
               connection_id: str, actor_id: str) -> None:
    row = db.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()
    if row is None:
        raise AccessError("connection not found")
    require_member(db, row["space_id"], actor_id)
    refuse_in_demo(db, row["space_id"], "disconnect the demo's banks")
    if row["owner_user_id"] != actor_id:
        raise AccessError("only the person who linked this bank can disconnect it")
    try:
        provider.remove(box.open(row["credential_enc"]))
    except ProviderError as e:
        log_event(logger, logging.WARNING, "provider_remove_failed", connection_id=connection_id,
                  exc=type(e).__name__)
    with transaction(db):
        # The bank's accounts, balances and transactions go with it (privacy policy, retention).
        purge.delete_connections(db, [connection_id])
        audit(db, row["space_id"], actor_id, "connection_disconnected", connection_id=connection_id)


# ------------------------------------------------------------------------ sync --

def sync_connection(db: sqlite3.Connection, provider: BankProvider, box: CredentialBox,
                    connection_id: str, *, reason: str = "manual",
                    today: date | None = None) -> SyncResult:
    conn = db.execute("SELECT c.*, h.timezone AS tz FROM connections c "
                      "JOIN spaces h ON h.id = c.space_id WHERE c.id = ?",
                      (connection_id,)).fetchone()
    if conn is None:
        raise ValueError("unknown connection")
    if conn["status"] == "disconnected":
        return SyncResult(connection_id, "disconnected")
    if conn["provider"] == "demo":  # made-up data (demo.py): there's nothing to sync
        return SyncResult(connection_id, "demo")
    today = today or datetime.now(ZoneInfo(conn["tz"])).date()

    run_id = new_id("sync")
    db.execute("INSERT INTO sync_runs (id, connection_id, reason, started_at) VALUES (?, ?, ?, ?)",
               (run_id, connection_id, reason, now()))
    # What it was linked for: transactions (banks and cards), investments (holdings), and
    # liabilities (card and loan terms, consented at link time).
    products = set(json.loads(conn["products"] or '["transactions"]'))
    token = box.open(conn["credential_enc"])
    try:
        batch = provider.sync(token, conn["sync_cursor"]) if "transactions" in products else None
        holdings = provider.holdings(token) if "investments" in products else None
    except ProviderError as e:
        status = ("reauth_required" if isinstance(e, ReauthRequired)
                  else conn["status"] if isinstance(e, ProviderUnavailable) else "error")
        # A bank that's due to be reconnected keeps working until then, so only "sign in again
        # now" replaces the warning; anything else would stop the polls and lose the warning.
        keep_warning = conn["status_detail"] == RECONNECT_SOON and not isinstance(e, ReauthRequired)
        if keep_warning:
            status = conn["status"]
        with transaction(db):
            if not keep_warning:
                db.execute("UPDATE connections SET status = ?, status_detail = ? WHERE id = ?",
                           (status, str(e), connection_id))
            db.execute("UPDATE sync_runs SET finished_at = ?, error = ? WHERE id = ?",
                       (now(), type(e).__name__, run_id))
        log_event(logger, logging.WARNING, "sync_failed", connection_id=connection_id,
                  exc=type(e).__name__, status=status)
        return SyncResult(connection_id, status, error=str(e))

    debts = None
    if "liabilities" in products:  # extra detail: a bank without cards or loans just has none
        try:
            debts = provider.liabilities(token)
        except ProviderError as e:
            log_event(logger, logging.INFO, "liabilities_unavailable", connection_id=connection_id,
                      exc=type(e).__name__)

    with transaction(db):
        result = _apply(db, conn, batch, today) if batch is not None else SyncResult(connection_id, "ok")
        if holdings is not None:
            _apply_holdings(db, conn, holdings, today)
        if debts is not None:
            _apply_liabilities(db, conn, *debts, today=today)
        result.provider_status = batch.update_status if batch is not None else None
        db.execute("UPDATE connections SET sync_cursor = ?, last_synced_at = ?, "
                   "status = CASE WHEN status_detail IS ? THEN status ELSE 'ok' END, "
                   "status_detail = CASE WHEN status_detail IS ? THEN status_detail END WHERE id = ?",
                   (batch.next_cursor if batch is not None else conn["sync_cursor"], now(),
                    RECONNECT_SOON, RECONNECT_SOON, connection_id))
        db.execute("UPDATE sync_runs SET finished_at = ?, added = ?, modified = ?, removed = ? WHERE id = ?",
                   (now(), result.added, result.modified, result.removed, run_id))
    log_event(logger, logging.INFO, "sync_done", connection_id=connection_id, reason=reason,
              added=result.added, modified=result.modified, removed=result.removed,
              transfers_paired=result.transfers_paired)
    return result


def add_fake_purchase(db: sqlite3.Connection, account_id: str, *, amount_minor: int, merchant: str,
                      primary: str | None, txn_date: str, pending: bool = False) -> str:
    """Dev only (``piglet-admin fake-purchase``; refused in production): a made-up purchase on
    ``account_id``, applied exactly as if the provider had sent it (categories, rules, transfer
    pairing, recurring), so piggy bank and large-charge alerts fire on the next proactive tick.
    It doesn't touch the sync cursor; a real sync never sees or removes it."""
    acct = db.execute("SELECT a.*, c.id AS conn_id FROM accounts a JOIN connections c ON c.id = a.connection_id "
                      "WHERE a.id = ?", (account_id,)).fetchone()
    if acct is None:
        raise ValueError("unknown account")
    conn = db.execute("SELECT * FROM connections WHERE id = ?", (acct["conn_id"],)).fetchone()
    pid = "fake-" + new_id("txn")
    txn = ProviderTxn(provider_txn_id=pid, provider_account_id=acct["provider_account_id"], date=txn_date,
                      authorized_date=txn_date, pending=pending, pending_provider_txn_id=None,
                      amount_minor=-abs(amount_minor), currency=acct["currency"], description=merchant.upper(),
                      merchant_name=merchant, category_primary=primary, category_detailed=None)
    with transaction(db):
        _apply(db, conn, SyncBatch(added=[txn]), date.fromisoformat(txn_date))
    return db.execute("SELECT id FROM transactions WHERE provider_txn_id = ?", (pid,)).fetchone()["id"]


def _apply(db: sqlite3.Connection, conn: sqlite3.Row, batch: SyncBatch, today: date) -> SyncResult:
    sid = conn["space_id"]
    result = SyncResult(conn["id"], "ok")
    for acct in batch.accounts:
        _upsert_account(db, conn, acct, today)
    accounts = {r["provider_account_id"]: r["id"] for r in db.execute(
        "SELECT id, provider_account_id FROM accounts WHERE connection_id = ?", (conn["id"],))}

    cats = categories.ids_by_key(db, sid)
    rules = db.execute("SELECT match_kind, match_value, category_id FROM categorization_rules "
                       "WHERE space_id = ? ORDER BY created_at", (sid,)).fetchall()
    touched: list[str] = []
    for txn, is_new in [(t, True) for t in batch.added] + [(t, False) for t in batch.modified]:
        account_id = accounts.get(txn.provider_account_id)
        if account_id is None:
            log_event(logger, logging.WARNING, "sync_txn_unknown_account", connection_id=conn["id"])
            continue
        tid = _upsert_txn(db, sid, account_id, txn, cats, rules)
        touched.append(tid)
        if is_new:
            result.added += 1
        else:
            result.modified += 1

    for rem in batch.removed:
        rows = db.execute(
            "SELECT id, transfer_pair_id FROM transactions WHERE provider_txn_id = ? AND removed_at IS NULL "
            "AND account_id IN (SELECT id FROM accounts WHERE connection_id = ?)",
            (rem.provider_txn_id, conn["id"])).fetchall()
        for r in rows:
            _unpair(db, r["id"], r["transfer_pair_id"])
            db.execute("UPDATE transactions SET removed_at = ?, updated_at = ? WHERE id = ?",
                       (now(), now(), r["id"]))
            result.removed += 1

    result.transfers_paired = pair_transfers(db, sid, touched)
    recurring.refresh(db, list(accounts.values()), today)
    return result


def _apply_holdings(db: sqlite3.Connection, conn: sqlite3.Row, hb: HoldingsBatch, today: date) -> None:
    """Replace the connection's positions with the provider's current ones (balances too)."""
    sid = conn["space_id"]
    for a in hb.accounts:
        _upsert_account(db, conn, a, today)
    accounts = {r["provider_account_id"]: r["id"] for r in db.execute(
        "SELECT id, provider_account_id FROM accounts WHERE connection_id = ?", (conn["id"],))}
    securities: dict[str, str] = {}
    for s in hb.securities:
        row = db.execute("SELECT id FROM securities WHERE space_id = ? AND provider_security_id = ?",
                         (sid, s.security_id)).fetchone()
        sec_id = row["id"] if row else new_id("sec")
        db.execute("INSERT INTO securities (id, space_id, provider_security_id, name, ticker, type, close_price_minor, "
                   "currency, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (space_id, provider_security_id) "
                   "DO UPDATE SET name = excluded.name, ticker = excluded.ticker, type = excluded.type, "
                   "close_price_minor = excluded.close_price_minor, currency = excluded.currency, "
                   "updated_at = excluded.updated_at",
                   (sec_id, sid, s.security_id, s.name, s.ticker, s.type, s.close_price_minor, s.currency, now()))
        securities[s.security_id] = sec_id
    db.execute("DELETE FROM holdings WHERE account_id IN (SELECT id FROM accounts WHERE connection_id = ?)",
               (conn["id"],))
    for h in hb.holdings:
        account_id, sec_id = accounts.get(h.provider_account_id), securities.get(h.security_id)
        if account_id is None or sec_id is None:
            continue
        db.execute("INSERT INTO holdings (account_id, security_id, space_id, quantity, price_minor, value_minor, "
                   "cost_basis_minor, currency, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (account_id, security_id) DO UPDATE SET quantity = excluded.quantity, "
                   "price_minor = excluded.price_minor, value_minor = excluded.value_minor, "
                   "cost_basis_minor = excluded.cost_basis_minor, updated_at = excluded.updated_at",
                   (account_id, sec_id, sid, h.quantity, h.price_minor, h.value_minor, h.cost_basis_minor,
                    h.currency, now()))


def _apply_liabilities(db: sqlite3.Connection, conn: sqlite3.Row, accounts: list[ProviderAccount],
                       debts: list[ProviderLiability], *, today: date) -> None:
    for a in accounts:
        _upsert_account(db, conn, a, today)
    ids = {r["provider_account_id"]: r["id"] for r in db.execute(
        "SELECT id, provider_account_id FROM accounts WHERE connection_id = ?", (conn["id"],))}
    for d in debts:
        account_id = ids.get(d.provider_account_id)
        if account_id is None:
            continue
        db.execute("INSERT INTO liabilities (account_id, space_id, kind, apr_percent, minimum_payment_minor, "
                   "next_payment_due_date, last_statement_balance_minor, last_statement_date, last_payment_minor, "
                   "last_payment_date, details_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (account_id) "
                   "DO UPDATE SET kind = excluded.kind, apr_percent = excluded.apr_percent, "
                   "minimum_payment_minor = excluded.minimum_payment_minor, "
                   "next_payment_due_date = excluded.next_payment_due_date, "
                   "last_statement_balance_minor = excluded.last_statement_balance_minor, "
                   "last_statement_date = excluded.last_statement_date, "
                   "last_payment_minor = excluded.last_payment_minor, last_payment_date = excluded.last_payment_date, "
                   "details_json = excluded.details_json, updated_at = excluded.updated_at",
                   (account_id, conn["space_id"], d.kind, d.apr_percent, d.minimum_payment_minor,
                    d.next_payment_due_date, d.last_statement_balance_minor, d.last_statement_date,
                    d.last_payment_minor, d.last_payment_date, json.dumps(d.details, default=str), now()))
        if d.kind == "credit":
            record_statement(db, account_id, conn["space_id"], d.last_statement_date, d.last_statement_balance_minor,
                             d.next_payment_due_date)


def record_statement(db: sqlite3.Connection, account_id: str, space_id: str, statement_date: str | None,
                     balance_minor: int | None, due_date: str | None) -> None:
    """Keep a card's latest statement (goals.py measures a card's carried balance from them). The
    due date is the one reported alongside it, kept only when it's after the statement, and never
    replaced by a later one (by then it may be the next statement's)."""
    if statement_date is None or balance_minor is None:
        return
    due = due_date if due_date and due_date > statement_date else None
    db.execute("INSERT INTO card_statements (account_id, space_id, statement_date, balance_minor, due_date, updated_at) "
               "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (account_id, statement_date) DO UPDATE SET "
               "balance_minor = excluded.balance_minor, due_date = coalesce(card_statements.due_date, excluded.due_date), "
               "updated_at = excluded.updated_at",
               (account_id, space_id, statement_date, balance_minor, due, now()))


def _upsert_account(db: sqlite3.Connection, conn: sqlite3.Row, a: ProviderAccount, today: date) -> None:
    row = db.execute("SELECT id FROM accounts WHERE connection_id = ? AND provider_account_id = ?",
                     (conn["id"], a.provider_account_id)).fetchone()
    if row:
        account_id = row["id"]
        db.execute("UPDATE accounts SET name = ?, official_name = ?, mask = ?, type = ?, subtype = ?, "
                   "currency = ?, closed_at = NULL WHERE id = ?",
                   (a.name, a.official_name, a.mask, a.type, a.subtype, a.currency, account_id))
    else:
        # New accounts are shared with the space by default (decision 2026-10-12);
        # the person who linked them can make them private.
        account_id = new_id("acct")
        db.execute(
            "INSERT INTO accounts (id, connection_id, space_id, provider_account_id, name, official_name, "
            "mask, type, subtype, currency, include_in_budget, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, conn["id"], conn["space_id"], a.provider_account_id, a.name, a.official_name,
             a.mask, a.type, a.subtype, a.currency, int(a.type in BUDGET_ACCOUNT_TYPES), now()),
        )
    db.execute(
        "INSERT INTO balance_snapshots (account_id, as_of_date, current_minor, available_minor, limit_minor) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (account_id, as_of_date) DO UPDATE SET "
        "current_minor = excluded.current_minor, available_minor = excluded.available_minor, "
        "limit_minor = excluded.limit_minor",
        (account_id, today.isoformat(), a.current_minor, a.available_minor, a.limit_minor),
    )


def _categorize(txn: ProviderTxn, cats: dict[str, str],
                rules: list[sqlite3.Row]) -> tuple[str | None, str]:
    merchant = (txn.merchant_name or "").lower()
    desc = txn.description.lower()
    for r in rules:
        value = r["match_value"].lower()
        if (r["match_kind"] == "merchant" and merchant and merchant == value) or \
           (r["match_kind"] == "description_contains" and value in desc):
            return r["category_id"], "rule"
    key = categories.key_for_provider(txn.category_primary, txn.category_detailed)
    return cats.get(key) or cats.get("uncategorized"), "provider"


def _upsert_txn(db: sqlite3.Connection, sid: str, account_id: str, t: ProviderTxn,
                cats: dict[str, str], rules: list[sqlite3.Row]) -> str:
    existing = db.execute("SELECT * FROM transactions WHERE account_id = ? AND provider_txn_id = ?",
                          (account_id, t.provider_txn_id)).fetchone()
    # A posted transaction replacing a pending one inherits what people did to it.
    inherit = existing
    if inherit is None and t.pending_provider_txn_id:
        inherit = db.execute("SELECT * FROM transactions WHERE account_id = ? AND provider_txn_id = ?",
                             (account_id, t.pending_provider_txn_id)).fetchone()

    if inherit is not None and inherit["category_source"] in STICKY_SOURCES:
        category_id, source = inherit["category_id"], inherit["category_source"]
    else:
        category_id, source = _categorize(t, cats, rules)

    # ``date`` is the day it happened (authorized), which is what months and piggy banks go by;
    # the bank's date (posted, once posted) is kept as posted_date.
    day = t.authorized_date or t.date
    fields = (day, t.authorized_date, t.date, int(t.pending), t.pending_provider_txn_id, t.amount_minor,
              t.currency, t.description, t.merchant_name, t.category_primary, t.category_detailed,
              category_id, source)
    if existing:
        if existing["amount_minor"] != t.amount_minor or existing["date"] != day:
            _unpair(db, existing["id"], existing["transfer_pair_id"])
        db.execute(
            "UPDATE transactions SET date = ?, authorized_date = ?, posted_date = ?, pending = ?, pending_provider_txn_id = ?, "
            "amount_minor = ?, currency = ?, raw_description = ?, merchant_name = ?, provider_category = ?, "
            "provider_category_detailed = ?, category_id = ?, category_source = ?, removed_at = NULL, "
            "updated_at = ? WHERE id = ?", (*fields, now(), existing["id"]))
        splits.fit(db, existing["id"])  # a split still adds up to it
        return existing["id"]

    tid = new_id("txn")
    note = reviewed_by = reviewed_at = pig = sorted_by = None
    excluded = 0
    if inherit is not None:
        note, reviewed_by, reviewed_at = inherit["note"], inherit["reviewed_by"], inherit["reviewed_at"]
        excluded, pig, sorted_by = inherit["budget_excluded"], inherit["piggy_bank_id"], inherit["piggy_bank_sorted_by"]
    elif t.amount_minor > 0 and t.merchant_name and category_id is not None and \
            len(feeds := piggy_banks.Feeds.load(db, sid).candidates(category_id, day[:7])) > 1:
        # A refund in a category several piggy banks share goes back into the one the purchase
        # it refunds was sorted into: the latest earlier purchase at the same merchant on this
        # account, in the same category and currency, sorted into one of them (the same amount
        # first). Without one it's asked about like a purchase; in any other category it simply
        # counts toward that category's piggy bank.
        match = db.execute(
            "SELECT piggy_bank_id FROM transactions WHERE account_id = ? AND merchant_name = ? AND amount_minor < 0 "
            "AND category_id = ? AND currency = ? AND piggy_bank_id IN (SELECT value FROM json_each(?)) "
            "AND removed_at IS NULL AND date <= ? ORDER BY amount_minor = ? DESC, date DESC, id DESC LIMIT 1",
            (account_id, t.merchant_name, category_id, t.currency, json.dumps(feeds), day,
             -t.amount_minor)).fetchone()
        pig = match["piggy_bank_id"] if match else None
    db.execute(
        "INSERT INTO transactions (id, account_id, space_id, provider_txn_id, date, authorized_date, posted_date, pending, "
        "pending_provider_txn_id, amount_minor, currency, raw_description, merchant_name, provider_category, "
        "provider_category_detailed, category_id, category_source, note, reviewed_by, reviewed_at, "
        "budget_excluded, piggy_bank_id, piggy_bank_sorted_by, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (tid, account_id, sid, t.provider_txn_id, *fields, note, reviewed_by, reviewed_at, excluded, pig, sorted_by,
         now(), now()),
    )
    if inherit is not None:  # the posted purchase takes over its pending one's split
        splits.move(db, inherit["id"], tid)
        splits.fit(db, tid)
    return tid


# ------------------------------------------------------------------- transfers --

def _unpair(db: sqlite3.Connection, txn_id: str, pair_id: str | None) -> None:
    if pair_id is None:
        return
    db.execute("UPDATE transactions SET is_transfer = 0, transfer_pair_id = NULL WHERE id IN (?, ?)",
               (txn_id, pair_id))


def pair_transfers(db: sqlite3.Connection, space_id: str, txn_ids: list[str]) -> int:
    """Pair each given unpaired posted transaction with its other side, closest date first."""
    paired = 0
    for tid in txn_ids:
        t = db.execute(
            "SELECT t.*, c.grp FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
            "WHERE t.id = ? AND t.transfer_pair_id IS NULL AND t.pending = 0 AND t.removed_at IS NULL",
            (tid,)).fetchone()
        if t is None or t["amount_minor"] == 0 or t["grp"] != "transfer":
            continue
        d = date.fromisoformat(t["date"])
        lo = (d - timedelta(days=TRANSFER_WINDOW_DAYS)).isoformat()
        hi = (d + timedelta(days=TRANSFER_WINDOW_DAYS)).isoformat()
        other = db.execute(
            "SELECT o.id FROM transactions o LEFT JOIN categories c ON c.id = o.category_id "
            "WHERE o.space_id = ? AND o.account_id != ? AND o.amount_minor = ? AND o.currency = ? "
            "AND o.transfer_pair_id IS NULL AND o.pending = 0 AND o.removed_at IS NULL "
            "AND o.date BETWEEN ? AND ? AND c.grp = 'transfer' "
            "ORDER BY abs(julianday(o.date) - julianday(?)), o.id LIMIT 1",
            (space_id, t["account_id"], -t["amount_minor"], t["currency"], lo, hi, t["date"]),
        ).fetchone()
        if other is None:
            continue
        db.execute("UPDATE transactions SET is_transfer = 1, transfer_pair_id = ? WHERE id = ?",
                   (other["id"], tid))
        db.execute("UPDATE transactions SET is_transfer = 1, transfer_pair_id = ? WHERE id = ?",
                   (tid, other["id"]))
        paired += 1
    return paired
