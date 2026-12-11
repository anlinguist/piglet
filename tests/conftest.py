from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import date

import pytest

from piglet.crypto import CredentialBox, generate_key
from piglet.db import connect, migrate
from piglet.spaces import User, accept_invites_for, create_space, create_user, invite
from piglet.providers.base import ProviderAccount, ProviderTxn, SyncBatch
from piglet.providers.fake import FakeProvider
from piglet.sync import link_connection, sync_connection

TODAY = date(2026, 10, 12)
_seq = itertools.count(1)


def acct(pid: str, *, name: str | None = None, type: str = "depository", current: int | None = 100_000,
         currency: str = "USD") -> ProviderAccount:
    return ProviderAccount(provider_account_id=pid, name=name or pid, official_name=None, mask=pid[-4:],
                           type=type, subtype=None, currency=currency, current_minor=current,
                           available_minor=current, limit_minor=None)


def txn(account: str, amount: int, *, id: str | None = None, date: str = "2026-10-05",
        merchant: str | None = "Store", description: str | None = None, pending: bool = False,
        pending_id: str | None = None, primary: str | None = "GENERAL_MERCHANDISE",
        detailed: str | None = None, currency: str = "USD", authorized: str | None = None) -> ProviderTxn:
    return ProviderTxn(provider_txn_id=id or f"t{next(_seq)}", provider_account_id=account, date=date,
                       authorized_date=authorized, pending=pending, pending_provider_txn_id=pending_id,
                       amount_minor=amount, currency=currency, description=description or merchant or "",
                       merchant_name=merchant, category_primary=primary, category_detailed=detailed)


@dataclass
class World:
    db: object
    provider: FakeProvider
    box: CredentialBox
    sid: str
    alex: User
    sam: User

    def link(self, user: User, institution: str = "Bank", kind: str = "banks") -> tuple[str, str]:
        """Link a fake connection for ``user``; returns (connection_id, access_token)."""
        self.provider.will_link(institution)
        conn_id = link_connection(self.db, self.provider, self.box, self.sid, user.id, "public-x", kind=kind)
        token = list(self.provider.items)[-1]
        return conn_id, token

    def sync(self, conn_id: str, token: str, batch: SyncBatch | None = None):
        if batch is not None:
            self.provider.queue(token, batch)
        return sync_connection(self.db, self.provider, self.box, conn_id, today=TODAY)

    def account_id(self, provider_account_id: str) -> str:
        return self.db.execute("SELECT id FROM accounts WHERE provider_account_id = ?",
                               (provider_account_id,)).fetchone()["id"]


def make_piggy_bank(db, space_id: str, actor_id: str, name: str, amount_minor: int, month: str = "2026-10", *,
                    category_ids: list[str] = (), new_categories: list[dict] = (), leftover: str = "reset",
                    leftover_to: str | None = None, emoji: str | None = None) -> str:
    """Create or update a piggy bank the way an accepted proposal does."""
    from piglet import piggy_banks
    raw = {"piggy_bank_id": None, "name": name, "emoji": emoji, "category_ids": list(category_ids),
           "new_categories": list(new_categories), "leftover": leftover, "leftover_to": leftover_to}
    items = piggy_banks.clean(db, space_id, [raw], [amount_minor])
    return piggy_banks.save(db, space_id, actor_id, items, month)[0]


@pytest.fixture
def frozen_today(monkeypatch):
    """The space's "today" is TODAY: for paths that read the clock themselves (accepting a
    proposal), so they agree with fixtures built around TODAY whatever the real date is."""
    from piglet import piggy_views
    monkeypatch.setattr(piggy_views, "space_today", lambda db, space_id: TODAY)
    return TODAY


@pytest.fixture
def db():
    d = connect(":memory:")
    migrate(d)
    return d


@pytest.fixture
def world(db) -> World:
    alex = create_user(db, "alex@example.com", "Alex")
    sid = create_space(db, "Riveras", alex)
    invite(db, sid, alex.id, "sam@example.com")
    sam = create_user(db, "sam@example.com", "Sam")
    assert accept_invites_for(db, sam) == [sid]
    return World(db, FakeProvider(), CredentialBox(generate_key()), sid, alex, sam)


# ---------------------------------------------------------------- milestone 3 --

import types as _types


def block_text(text):
    return _types.SimpleNamespace(type="text", text=text)


def block_tool(name, args, id=None):
    return _types.SimpleNamespace(type="tool_use", name=name, input=args, id=id or f"tu_{next(_seq)}")


class FakeBackend:
    """Scripted model: each entry is a list of content blocks (or an Exception) for one call."""

    model = "fake-model"

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    async def turn(self, *, system, tools, messages, on_text, on_usage=None):
        import copy
        self.calls.append({"system": system, "tools": tools, "messages": copy.deepcopy(messages)})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if on_usage is not None:  # the API's message_start: input, and output only 1 until the end
            on_usage(_types.SimpleNamespace(input_tokens=100, output_tokens=1))
        for b in step:
            if b.type == "text":
                await on_text(b.text)
        stop = "tool_use" if any(b.type == "tool_use" for b in step) else "end_turn"
        usage = _types.SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                                       cache_creation_input_tokens=0)
        return _types.SimpleNamespace(content=step, stop_reason=stop, usage=usage)


@pytest.fixture
def home(tmp_path):
    """A file-backed space: Alex (owner) and Sam. Alex links a shared joint
    account and a private card; Sam links a private card."""
    from piglet.spaces import set_account_visibility
    path = tmp_path / "home.sqlite3"
    db = connect(path)
    migrate(db)
    alex = create_user(db, "alex@example.com", "Alex")
    sid = create_space(db, "Home", alex, timezone="America/Denver")
    invite(db, sid, alex.id, "sam@example.com")
    sam = create_user(db, "sam@example.com", "Sam")
    accept_invites_for(db, sam)
    w = World(db, FakeProvider(), CredentialBox(generate_key()), sid, alex, sam)
    a_conn, a_tok = w.link(alex, "Big Bank")
    w.sync(a_conn, a_tok, SyncBatch(accounts=[acct("joint"), acct("a-card", type="credit")], added=[
        txn("joint", -6_000, merchant="Safeway", primary="FOOD_AND_DRINK", detailed="FOOD_AND_DRINK_GROCERIES",
            date="2026-10-03"),
        txn("a-card", -25_000, merchant="Golf Shop", date="2026-10-04")]))
    s_conn, s_tok = w.link(sam, "Card Co")
    w.sync(s_conn, s_tok, SyncBatch(accounts=[acct("s-card", type="credit")], added=[
        txn("s-card", -9_000, merchant="Gift Store", date="2026-10-05")]))
    set_account_visibility(db, w.account_id("a-card"), alex.id, "private")
    set_account_visibility(db, w.account_id("s-card"), sam.id, "private")
    w.path = path
    return w
