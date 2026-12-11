"""Investments (holdings) and liabilities (card and loan terms): synced by what a connection was
linked for, visible by account like everything else, and deleted with the connection."""

from __future__ import annotations

from piglet import queries
from piglet.providers.base import HoldingsBatch, ProviderHolding, ProviderLiability, ProviderSecurity, SyncBatch
from piglet.scope import Audience, scope_for
from piglet.spaces import set_account_visibility
from piglet.sync import disconnect
from piglet.webhooks import handle

from .conftest import acct


def brokerage(world, user):
    conn, tok = world.link(user, "Brokerage", kind="investments")
    world.provider.holdings_for[tok] = HoldingsBatch(
        accounts=[acct("ira", type="investment", current=5_000_000), acct("taxable", type="investment", current=1_200_000)],
        securities=[ProviderSecurity("s-vti", "Vanguard Total Stock Market ETF", "VTI", "etf", 28_000, "USD"),
                    ProviderSecurity("s-cash", "U S Dollar", None, "cash", 100, "USD")],
        holdings=[ProviderHolding("ira", "s-vti", "171.4", 28_000, 4_799_200, 3_000_000, "USD"),
                  ProviderHolding("ira", "s-cash", "20080", 100, 200_800, None, "USD"),
                  ProviderHolding("taxable", "s-vti", "42.857", 28_000, 1_199_996, 1_000_000, "USD")])
    world.sync(conn, tok)
    return conn, tok


def test_investments_sync_without_transactions_and_follow_visibility(world):
    conn, tok = brokerage(world, world.alex)
    assert world.provider.cursors_seen == []  # an investments Item never calls /transactions/sync
    space = scope_for(world.db, Audience(world.sid))
    rows = queries.holdings(world.db, space)
    assert [(r["account"], r["ticker"], r["value_minor"]) for r in rows][:2] == [
        ("ira", "VTI", 4_799_200), ("taxable", "VTI", 1_199_996)]
    # The IRA made private: gone from the space's view, still in Alex's.
    set_account_visibility(world.db, world.account_id("ira"), world.alex.id, "private")
    assert {r["account"] for r in queries.holdings(world.db, scope_for(world.db, Audience(world.sid)))} == {"taxable"}
    assert {r["account"] for r in queries.holdings(world.db, scope_for(world.db, Audience(world.sid, world.alex.id)))} \
        == {"ira", "taxable"}
    assert {r["account"] for r in queries.holdings(world.db, scope_for(world.db, Audience(world.sid, world.sam.id)))} \
        == {"taxable"}
    # A holdings webhook pulls again; disconnecting deletes holdings and the securities with them.
    item = world.db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (conn,)).fetchone()[0]
    world.db.execute("UPDATE connections SET provider = 'plaid' WHERE id = ?", (conn,))
    assert handle(world.db, {"webhook_type": "HOLDINGS", "webhook_code": "DEFAULT_UPDATE", "item_id": item}).sync
    world.db.execute("UPDATE connections SET provider = 'fake' WHERE id = ?", (conn,))
    disconnect(world.db, world.provider, world.box, conn, world.alex.id)
    assert world.db.execute("SELECT count(*) FROM holdings").fetchone()[0] == 0
    assert world.db.execute("SELECT count(*) FROM securities").fetchone()[0] == 0


def test_card_and_loan_terms_and_net_worth(world):
    conn, tok = world.link(world.alex, "Big Bank")
    world.provider.liabilities_for[tok] = (
        [acct("card", type="credit", current=150_000), acct("mortgage", type="loan", current=30_000_000)],
        [ProviderLiability("card", "credit", 24.99, 3_500, "2026-11-05", 150_000, 20_000, "2026-10-05", {}),
         ProviderLiability("mortgage", "mortgage", 3.25, 210_000, "2026-11-01", None, 210_000, "2026-10-01",
                           {"loan_term": "30 year"})])
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk", current=800_000)]))
    space = scope_for(world.db, Audience(world.sid))
    debts = {r["account"]: r for r in queries.liabilities(world.db, space)}
    assert (debts["card"]["apr_percent"], debts["card"]["balance_minor"]) == (24.99, 150_000)
    assert debts["mortgage"]["minimum_payment_minor"] == 210_000
    brokerage(world, world.sam)
    [nw] = queries.net_worth(world.db, scope_for(world.db, Audience(world.sid)))  # scopes are fixed sets: rebuild
    assert nw == {"currency": "USD", "cash_minor": 800_000, "investments_minor": 6_200_000,
                  "owed_minor": 30_150_000, "net_minor": 800_000 + 6_200_000 - 30_150_000}


def test_a_bank_without_cards_or_loans_still_syncs(world):
    conn, tok = world.link(world.alex)  # no liabilities scripted: the provider says none
    result = world.sync(conn, tok, SyncBatch(accounts=[acct("chk")]))
    assert result.status == "ok"
    assert world.db.execute("SELECT status FROM connections WHERE id = ?", (conn,)).fetchone()[0] == "ok"
