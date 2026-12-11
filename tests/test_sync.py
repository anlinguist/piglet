from __future__ import annotations

from piglet import planning
from piglet.categories import ids_by_key
from piglet.spaces import AccessError
from piglet.providers.base import ProviderUnavailable, ReauthRequired, RemovedTxn, SyncBatch
from piglet.scope import Audience, scope_for

import pytest

from .conftest import acct, txn


def rows(w, where="1=1"):
    return w.db.execute(f"SELECT t.*, c.key AS cat_key FROM transactions t "
                        f"LEFT JOIN categories c ON c.id = t.category_id WHERE {where} ORDER BY t.date, t.id").fetchall()


def test_link_stores_only_encrypted_credential(world):
    conn, token = world.link(world.alex, "Big Bank")
    row = world.db.execute("SELECT * FROM connections WHERE id = ?", (conn,)).fetchone()
    assert token.encode() not in row["credential_enc"]
    assert world.box.open(row["credential_enc"]) == token
    assert (row["institution_name"], row["owner_user_id"]) == ("Big Bank", world.alex.id)


def test_non_member_cannot_link(world):
    from piglet.spaces import create_user
    from piglet.sync import link_connection
    stranger = create_user(world.db, "x@example.com", "X")
    with pytest.raises(AccessError):
        link_connection(world.db, world.provider, world.box, world.sid, stranger.id, "public-x")


def test_initial_sync_accounts_balances_and_categories(world):
    conn, tok = world.link(world.alex)
    result = world.sync(conn, tok, SyncBatch(
        accounts=[acct("chk", current=250_000), acct("inv", type="investment")],
        added=[txn("chk", -4_250, merchant="Blue Bottle", primary="FOOD_AND_DRINK"),
               txn("chk", 300_000, merchant="Payroll", primary="INCOME")]))
    assert (result.status, result.added) == ("ok", 2)
    assert [(r["merchant_name"], r["amount_minor"], r["cat_key"]) for r in rows(world)] == [
        ("Blue Bottle", -4_250, "dining"), ("Payroll", 300_000, "income")]
    bal = world.db.execute("SELECT * FROM balance_snapshots WHERE account_id = ?",
                           (world.account_id("chk"),)).fetchone()
    assert (bal["as_of_date"], bal["current_minor"]) == ("2026-10-12", 250_000)
    budget_flags = dict(world.db.execute("SELECT provider_account_id, include_in_budget FROM accounts").fetchall())
    assert budget_flags == {"chk": 1, "inv": 0}


def test_cursor_advances_with_data_and_resync_is_idempotent(world):
    conn, tok = world.link(world.alex)
    batch = SyncBatch(accounts=[acct("chk")], added=[txn("chk", -100, id="t-a")], next_cursor="c1")
    world.sync(conn, tok, batch)
    # Same data replayed (e.g. a crash before commit last time) changes nothing.
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")], added=[txn("chk", -100, id="t-a")],
                                    next_cursor="c2"))
    assert len(rows(world)) == 1
    assert world.provider.cursors_seen == [None, "c1"]
    cursor = world.db.execute("SELECT sync_cursor FROM connections").fetchone()[0]
    assert cursor == "c2"


def test_failed_sync_keeps_cursor_and_flags_reauth(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")], next_cursor="c1"))
    world.provider.fail_with = ReauthRequired("Sign in again")
    result = world.sync(conn, tok)
    row = world.db.execute("SELECT * FROM connections").fetchone()
    assert (result.status, row["status"], row["sync_cursor"]) == ("reauth_required", "reauth_required", "c1")
    run = world.db.execute("SELECT error FROM sync_runs ORDER BY started_at DESC, id DESC").fetchone()
    assert run["error"] == "ReauthRequired"

    world.provider.fail_with = ProviderUnavailable("down")
    assert world.sync(conn, tok).status == "reauth_required"  # a transient error doesn't clear the flag

    world.provider.fail_with = None
    assert world.sync(conn, tok).status == "ok"
    assert world.db.execute("SELECT status FROM connections").fetchone()[0] == "ok"


def test_modified_and_removed(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")],
                                    added=[txn("chk", -100, id="t1"), txn("chk", -200, id="t2")]))
    world.sync(conn, tok, SyncBatch(modified=[txn("chk", -150, id="t1")],
                                    removed=[RemovedTxn("t2", "chk")]))
    live = rows(world, "removed_at IS NULL")
    assert [(r["provider_txn_id"], r["amount_minor"]) for r in live] == [("t1", -150)]


def test_user_category_survives_updates_and_pending_to_posted(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")],
                                    added=[txn("chk", -800, id="p1", pending=True, merchant="Costco")]))
    scope = scope_for(world.db, Audience(world.sid, world.alex.id))
    cats = ids_by_key(world.db, world.sid)
    pending_id = rows(world)[0]["id"]
    planning.set_category(world.db, scope, world.alex.id, [pending_id], cats["groceries"])
    world.db.execute("UPDATE transactions SET note = 'split with Sam' WHERE id = ?", (pending_id,))

    # Plaid posts it under a new id and removes the pending one in the same batch.
    world.sync(conn, tok, SyncBatch(added=[txn("chk", -812, id="x1", pending_id="p1", merchant="Costco")],
                                    removed=[RemovedTxn("p1", "chk")]))
    (posted,) = rows(world, "removed_at IS NULL")
    assert (posted["provider_txn_id"], posted["amount_minor"]) == ("x1", -812)
    assert (posted["cat_key"], posted["category_source"], posted["note"]) == ("groceries", "user", "split with Sam")

    world.sync(conn, tok, SyncBatch(modified=[txn("chk", -812, id="x1", merchant="Costco Wholesale")]))
    assert rows(world, "removed_at IS NULL")[0]["cat_key"] == "groceries"


def test_rules_beat_provider_categories(world):
    cats = ids_by_key(world.db, world.sid)
    planning.add_rule(world.db, world.sid, world.sam.id, match_kind="merchant",
                      match_value="target", category_id=cats["groceries"])
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")], added=[
        txn("chk", -100, merchant="Target"), txn("chk", -100, merchant="Targetted Ads LLC")]))
    assert sorted((r["merchant_name"], r["cat_key"], r["category_source"]) for r in rows(world)) == [
        ("Target", "groceries", "rule"), ("Targetted Ads LLC", "shopping", "provider")]


def test_credit_card_payment_between_space_accounts_pairs(world):
    a_conn, a_tok = world.link(world.alex, "Big Bank")
    world.sync(a_conn, a_tok, SyncBatch(accounts=[acct("chk")], added=[
        txn("chk", -50_000, id="pay", date="2026-10-03", merchant=None, description="CARD EPAYMENT",
            primary="LOAN_PAYMENTS", detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
        txn("chk", -50_000, id="tv", date="2026-10-04", merchant="TV Store")]))
    # The card is Sam's, on another connection, and arrives in a later sync.
    s_conn, s_tok = world.link(world.sam, "Card Co")
    result = world.sync(s_conn, s_tok, SyncBatch(accounts=[acct("card", type="credit")], added=[
        txn("card", 50_000, id="recv", date="2026-10-05", merchant=None, description="PAYMENT RECEIVED",
            primary="TRANSFER_IN")]))
    assert result.transfers_paired == 1
    paired = {r["provider_txn_id"]: r["is_transfer"] for r in rows(world)}
    assert paired == {"pay": 1, "tv": 0, "recv": 1}

    scope = scope_for(world.db, Audience(world.sid))
    from piglet import queries
    flow = queries.cash_flow(world.db, scope, date_from="2026-10-01", date_to="2026-10-31")
    assert flow[0]["spending_minor"] == 50_000  # only the TV


def test_unrelated_equal_amounts_do_not_pair(world):
    conn, tok = world.link(world.alex)
    result = world.sync(conn, tok, SyncBatch(accounts=[acct("a"), acct("b")], added=[
        txn("a", -5_000, merchant="Dinner"), txn("b", 5_000, merchant="Refund", primary="GENERAL_MERCHANDISE"),
        # One side looks like a transfer, the other is a purchase: still not a pair.
        txn("a", -7_000, merchant="Venmo", primary="TRANSFER_OUT"), txn("b", 7_000, merchant="Return")]))
    assert result.transfers_paired == 0


def test_removing_one_side_unpairs_the_other(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("a"), acct("b")], added=[
        txn("a", -5_000, id="out", primary="TRANSFER_OUT"), txn("b", 5_000, id="in", primary="TRANSFER_IN")]))
    world.sync(conn, tok, SyncBatch(removed=[RemovedTxn("out", "a")]))
    (inn,) = rows(world, "provider_txn_id = 'in'")
    assert (inn["is_transfer"], inn["transfer_pair_id"]) == (0, None)


def test_relinking_same_item_replaces_credential(world):
    from piglet.providers.base import LinkedItem
    from piglet.sync import link_connection
    conn, _ = world.link(world.alex)
    item_id = world.db.execute("SELECT provider_item_id FROM connections").fetchone()[0]
    world.provider.exchange = lambda public_token: LinkedItem("access-new", item_id, "ins", "Bank")
    assert link_connection(world.db, world.provider, world.box, world.sid, world.alex.id, "p") == conn
    row = world.db.execute("SELECT * FROM connections").fetchone()
    assert world.box.open(row["credential_enc"]) == "access-new"


def test_a_failure_after_the_exchange_removes_the_new_item(world, monkeypatch):
    """Past the exchange the Item exists and is billed; if Piglet can't store its token, nothing
    ever could remove it, so it's removed right away and the error still surfaces."""
    import sqlite3
    from piglet.sync import link_connection
    world.provider.will_link("Big Bank")
    monkeypatch.setattr(world.box, "seal", lambda secret: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        link_connection(world.db, world.provider, world.box, world.sid, world.alex.id, "p")
    assert world.provider.removed == list(world.provider.items)
    monkeypatch.undo()
    # The database step failing (here: the write lock) does the same.
    world.db.execute("CREATE TRIGGER no_links BEFORE INSERT ON connections BEGIN "
                     "SELECT RAISE(ABORT, 'database is locked'); END")
    with pytest.raises(sqlite3.DatabaseError):
        link_connection(world.db, world.provider, world.box, world.sid, world.alex.id, "p")
    assert world.provider.removed == list(world.provider.items)
    assert world.db.execute("SELECT count(*) FROM connections").fetchone()[0] == 0


def test_a_failed_relink_keeps_an_item_a_connection_already_has(world):
    from piglet.providers.base import LinkedItem
    from piglet.spaces import AccessError, create_space
    from piglet.sync import link_connection
    world.link(world.alex)
    item_id = world.db.execute("SELECT provider_item_id FROM connections").fetchone()[0]
    other = create_space(world.db, "Work", world.alex)
    world.provider.exchange = lambda public_token: LinkedItem("access-again", item_id, "ins", "Bank")
    with pytest.raises(AccessError):  # already linked in the first space: that Item is in use
        link_connection(world.db, world.provider, world.box, other, world.alex.id, "p")
    assert world.provider.removed == []


def test_duplicate_login_is_refused_before_exchange(world):
    from piglet.sync import AlreadyLinked, LinkedAccountHint, link_connection
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk-1234", name="Checking")]))
    exchanged = len(world.provider.items)
    same = [LinkedAccountHint("Checking", "1234")]
    # Sam linking the joint account again would count it twice.
    with pytest.raises(AlreadyLinked, match=r"Checking ••1234\) is already connected in this space by Alex"):
        link_connection(world.db, world.provider, world.box, world.sid, world.sam.id, "p",
                        institution_id="ins_fake", accounts=same)
    assert len(world.provider.items) == exchanged
    assert world.db.execute("SELECT count(*) FROM audit_events WHERE event = 'connection_duplicate_refused'").fetchone()[0] == 1
    # Another institution, another mask, or no hints at all: linked as usual.
    for inst, hint in (("ins_other", same), ("ins_fake", [LinkedAccountHint("Checking", "9876")]), (None, [])):
        link_connection(world.db, world.provider, world.box, world.sid, world.sam.id, "p",
                        institution_id=inst, accounts=hint)
    # A disconnected connection doesn't block linking the bank again.
    world.db.execute("UPDATE connections SET status = 'disconnected' WHERE id = ?", (conn,))
    link_connection(world.db, world.provider, world.box, world.sid, world.alex.id, "p",
                    institution_id="ins_fake", accounts=same)


def test_disconnect_only_by_linker(world):
    from piglet.sync import disconnect
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")], added=[txn("chk", -500, date="2026-10-01")]))
    assert world.db.execute("SELECT count(*) FROM transactions").fetchone()[0] == 1
    with pytest.raises(AccessError):
        disconnect(world.db, world.provider, world.box, conn, world.sam.id)
    disconnect(world.db, world.provider, world.box, conn, world.alex.id)
    assert world.provider.removed == [tok]
    # Its accounts, transactions and the connection itself are deleted.
    for table in ("connections", "accounts", "transactions", "balance_snapshots", "sync_runs"):
        assert world.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table
