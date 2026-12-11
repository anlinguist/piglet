from __future__ import annotations

import json
from decimal import Decimal

import httpx2
import pytest

from piglet.providers.base import ProviderUnavailable, ReauthRequired
from piglet.providers.plaid import PlaidError, PlaidProvider, to_minor


def make(handler):
    calls = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        status, data = handler(request.url.path, body, len(calls))
        return httpx2.Response(status, json=data)

    p = PlaidProvider("cid", "sec", http=httpx2.Client(transport=httpx2.MockTransport(wrapped)))
    return p, calls


def plaid_txn(tid, amount, **kw):
    return {"transaction_id": tid, "account_id": "acc1", "amount": amount, "iso_currency_code": "USD",
            "date": "2026-10-01", "authorized_date": None, "pending": False, "pending_transaction_id": None,
            "name": "COFFEE", "merchant_name": "Blue Bottle",
            "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_COFFEE"},
            **kw}


ACCOUNT = {"account_id": "acc1", "name": "Checking", "official_name": None, "mask": "0000",
           "type": "depository", "subtype": "checking",
           "balances": {"current": 110.1, "available": 100, "limit": None, "iso_currency_code": "USD"}}


def test_to_minor_is_exact():
    assert to_minor(Decimal("0.1") + Decimal("0.2"), "USD") == 30
    assert to_minor(Decimal("12.345"), "USD") == 1234   # banker's rounding
    assert to_minor(Decimal("500"), "JPY") == 500
    assert to_minor(None, "USD") is None


def test_sync_paginates_and_normalizes_sign(world=None):
    pages = {
        None: {"added": [plaid_txn("t1", 4.25)], "modified": [], "removed": [],
               "next_cursor": "c1", "has_more": True, "accounts": [ACCOUNT]},
        "c1": {"added": [plaid_txn("t2", -1500.00)], "modified": [], "removed": [{"transaction_id": "t0", "account_id": "acc1"}],
               "next_cursor": "c2", "has_more": False, "accounts": [ACCOUNT]},
    }
    loan = {**ACCOUNT, "account_id": "loan1", "name": "Mortgage", "type": "loan",
            "balances": {"current": 300000, "iso_currency_code": "USD"}}

    def handler(path, body, n):
        if path == "/accounts/get":
            return 200, {"accounts": [ACCOUNT, loan]}
        return 200, {**pages[body.get("cursor")], "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE"}

    p, calls = make(handler)
    batch = p.sync("access-sandbox-x", None)
    assert [(t.provider_txn_id, t.amount_minor) for t in batch.added] == [("t1", -425), ("t2", 150_000)]
    assert [r.provider_txn_id for r in batch.removed] == ["t0"]
    assert (batch.next_cursor, batch.update_status) == ("c2", "HISTORICAL_UPDATE_COMPLETE")
    a, mortgage = batch.accounts  # the quiet loan comes from /accounts/get
    assert (a.current_minor, a.available_minor, a.limit_minor) == (11_010, 10_000, None)
    assert (mortgage.name, mortgage.type, mortgage.current_minor) == ("Mortgage", "loan", 30_000_000)
    assert all(body["client_id"] == "cid" and body["access_token"] == "access-sandbox-x" for _, body in calls)
    assert batch.added[0].category_primary == "FOOD_AND_DRINK"


def test_mutation_during_pagination_restarts_from_original_cursor():
    def handler(path, body, n):
        if path == "/accounts/get":
            return 200, {"accounts": []}
        if n == 2:
            return 400, {"error_type": "TRANSACTIONS_ERROR",
                         "error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"}
        if body.get("cursor") in (None, "start"):
            return 200, {"added": [plaid_txn("t1", 1)], "modified": [], "removed": [],
                         "next_cursor": "mid", "has_more": True, "accounts": []}
        return 200, {"added": [plaid_txn("t2", 2)], "modified": [], "removed": [],
                     "next_cursor": "end", "has_more": False, "accounts": []}

    p, calls = make(handler)
    batch = p.sync("tok", "start")
    sync_calls = [body.get("cursor") for path, body in calls if path == "/transactions/sync"]
    assert sync_calls == ["start", "mid", "start", "mid"]
    assert [path for path, _ in calls][-1] == "/accounts/get"  # once, after the successful pass
    assert [t.provider_txn_id for t in batch.added] == ["t1", "t2"]  # partial pages discarded


@pytest.mark.parametrize("status,data,exc", [
    (400, {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED", "display_message": None}, ReauthRequired),
    (429, {"error_type": "RATE_LIMIT_EXCEEDED", "error_code": "TRANSACTIONS_LIMIT"}, ProviderUnavailable),
    (500, {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR"}, ProviderUnavailable),
    (400, {"error_type": "INVALID_REQUEST", "error_code": "MISSING_FIELDS",
           "error_message": "secret leaked here access-sandbox-123"}, PlaidError),
])
def test_errors_map_to_safe_exceptions(status, data, exc):
    p, _ = make(lambda path, body, n: (status, data))
    with pytest.raises(exc) as info:
        p.sync("tok", None)
    assert "access-sandbox" not in str(info.value)


def test_transport_error_is_unavailable():
    def boom(request):
        raise httpx2.ConnectError("nope")
    p = PlaidProvider("cid", "sec", http=httpx2.Client(transport=httpx2.MockTransport(boom)))
    with pytest.raises(ProviderUnavailable):
        p.sync("tok", None)


def test_link_token_and_update_mode():
    p, calls = make(lambda path, body, n: (200, {"link_token": "link-sandbox-1"}))
    assert p.link_token("usr_1") == "link-sandbox-1"
    p.link_token("usr_1", access_token="tok", redirect_uri="https://piglet.test/app/oauth")
    new, update = calls[0][1], calls[1][1]
    assert new["products"] == ["transactions"] and new["user"] == {"client_user_id": "usr_1"}
    assert "redirect_uri" not in new
    assert "products" not in update and update["access_token"] == "tok"
    assert update["redirect_uri"] == "https://piglet.test/app/oauth"


def test_exchange_looks_up_institution_name():
    responses = {
        "/item/public_token/exchange": {"access_token": "access-1", "item_id": "item-1"},
        "/item/get": {"item": {"institution_id": "ins_3"}},
        "/institutions/get_by_id": {"institution": {"name": "Big Bank"}},
    }
    p, _ = make(lambda path, body, n: (200, responses[path]))
    item = p.exchange("public-1")
    assert (item.access_token, item.item_id, item.institution_name) == ("access-1", "item-1", "Big Bank")


def test_exchange_removes_the_item_when_the_lookup_after_it_fails():
    def handler(path, body, n):
        if path == "/item/public_token/exchange":
            return 200, {"access_token": "access-1", "item_id": "item-1"}
        if path == "/item/get":
            return 500, {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR"}
        return 200, {"removed": True}

    p, calls = make(handler)
    with pytest.raises(ProviderUnavailable):
        p.exchange("public-1")
    assert calls[-1] == ("/item/remove", {"client_id": "cid", "secret": "sec", "access_token": "access-1"})


def test_sandbox_helper_refuses_production():
    p = PlaidProvider("cid", "sec", env="production",
                      http=httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(500))))
    with pytest.raises(RuntimeError):
        p.sandbox_public_token()
