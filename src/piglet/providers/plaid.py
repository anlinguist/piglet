"""A small Plaid client over httpx2 (Transactions product only).

Plaid's own SDK is a large generated client on a different HTTP stack. Piglet needs
six endpoints, so this keeps one HTTP client in the project.

Normalization happens here so nothing downstream sees Plaid's conventions:

* Plaid amounts are positive for money *leaving* the account; Piglet's are negative.
* Amounts are parsed as ``Decimal`` (never float) and converted to minor units.
* Balances keep Plaid's meaning (for credit and loans, ``current`` is the amount owed).
* Accounts come from ``/accounts/get`` on every sync: ``/transactions/sync`` only lists
  accounts with transactions on that page, which misses loans, retirement accounts and
  anything quiet. ``/accounts/get`` returns cached balances and costs nothing extra.

Security: the access token is only ever in request bodies, never in URLs or logs.
Error messages shown to users come from ``display_message`` or a fixed string,
never from raw response bodies.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import httpx2

from ..logs import log_event
from .base import (
    BankProvider, HoldingsBatch, LinkedItem, ProviderAccount, ProviderError, ProviderHolding, ProviderLiability, ProviderSecurity, ProviderTxn, ProviderUnavailable, ReauthRequired, RemovedTxn, SyncBatch,
)

logger = logging.getLogger(__name__)

HOSTS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}
API_VERSION = "2020-09-14"
SYNC_PAGE_SIZE = 500
MAX_SYNC_PAGES = 200            # 100k transactions per call; a runaway guard, not a real limit
MAX_PAGINATION_RESTARTS = 3

_ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "ISK", "HUF", "TWD", "UGX", "XAF", "XOF"}
_ACCOUNT_TYPES = {"depository", "credit", "loan", "investment"}
_REAUTH_CODES = {"ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "ACCESS_NOT_GRANTED",
                 "INVALID_UPDATED_USERNAME", "USER_PERMISSION_REVOKED"}
_TEMPORARY_TYPES = {"RATE_LIMIT_EXCEEDED", "API_ERROR", "INSTITUTION_ERROR"}


class PlaidError(ProviderError):
    def __init__(self, message: str, *, error_type: str = "", error_code: str = "",
                 request_id: str = "") -> None:
        super().__init__(message)
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id


class _MutationDuringPagination(Exception):
    pass


def to_minor(amount: Decimal | int | float | str | None, currency: str) -> int | None:
    if amount is None:
        return None
    exp = 0 if currency.upper() in _ZERO_DECIMAL else 2
    return int(Decimal(str(amount)).scaleb(exp).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _rate(value: Any) -> float | None:
    """A percentage (12.5 = 12.5%): a rate, not money, so a float is fine to store."""
    return None if value is None else float(value)


def _iso_date(value: Any) -> str | None:
    """A 'YYYY-MM-DD' date as sent, or None when it's missing or isn't one."""
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _currency(obj: dict[str, Any]) -> str:
    return (obj.get("iso_currency_code") or obj.get("unofficial_currency_code") or "USD").upper()


def _account(a: dict[str, Any]) -> ProviderAccount:
    bal = a.get("balances") or {}
    cur = _currency(bal)
    typ = a.get("type") or "other"
    return ProviderAccount(
        provider_account_id=a["account_id"],
        name=a.get("name") or a.get("official_name") or "Account",
        official_name=a.get("official_name"),
        mask=a.get("mask"),
        type=typ if typ in _ACCOUNT_TYPES else "other",
        subtype=a.get("subtype"),
        currency=cur,
        current_minor=to_minor(bal.get("current"), cur),
        available_minor=to_minor(bal.get("available"), cur),
        limit_minor=to_minor(bal.get("limit"), cur),
    )


def _txn(t: dict[str, Any]) -> ProviderTxn:
    cur = _currency(t)
    pfc = t.get("personal_finance_category") or {}
    amount = to_minor(t["amount"], cur)
    return ProviderTxn(
        provider_txn_id=t["transaction_id"],
        provider_account_id=t["account_id"],
        date=t["date"],
        authorized_date=t.get("authorized_date"),
        pending=bool(t.get("pending")),
        pending_provider_txn_id=t.get("pending_transaction_id"),
        amount_minor=-amount if amount is not None else 0,  # Plaid: positive = out
        currency=cur,
        description=t.get("name") or t.get("original_description") or "",
        merchant_name=t.get("merchant_name"),
        category_primary=pfc.get("primary"),
        category_detailed=pfc.get("detailed"),
    )


class PlaidProvider(BankProvider):
    name = "plaid"

    def __init__(self, client_id: str, secret: str, *, env: str = "sandbox",
                 webhook_url: str | None = None, client_name: str = "Piglet",
                 days_requested: int = 730, http: httpx2.Client | None = None) -> None:
        if env not in HOSTS:
            raise ValueError(f"PLAID_ENV must be one of {sorted(HOSTS)}")
        self.env = env
        self._auth = {"client_id": client_id, "secret": secret}
        self._webhook = webhook_url
        self._client_name = client_name
        self._days = days_requested
        self._http = http or httpx2.Client(timeout=30, follow_redirects=False)
        self._base = HOSTS[env]

    # ------------------------------------------------------------- transport --
    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = self._http.post(self._base + path, json={**self._auth, **body},
                                   headers={"Plaid-Version": API_VERSION})
        except httpx2.HTTPError as e:
            log_event(logger, logging.WARNING, "plaid_transport_error", path=path, exc=type(e).__name__)
            raise ProviderUnavailable("Couldn't reach Plaid. Try again in a few minutes.") from None
        try:
            data = json.loads(resp.content, parse_float=Decimal)
        except ValueError:
            data = {}
        if resp.status_code == 200 and isinstance(data, dict):
            return data
        self._raise(path, resp.status_code, data if isinstance(data, dict) else {})
        raise AssertionError("unreachable")

    def _raise(self, path: str, status: int, data: dict[str, Any]) -> None:
        etype, code = str(data.get("error_type", "")), str(data.get("error_code", ""))
        rid = str(data.get("request_id", ""))
        log_event(logger, logging.WARNING, "plaid_error", path=path, status=status,
                  error_type=etype, error_code=code, request_id=rid)
        if code == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION":
            raise _MutationDuringPagination()
        display = data.get("display_message")
        if code in _REAUTH_CODES:
            raise ReauthRequired(display or "Your bank needs you to sign in again.")
        if etype in _TEMPORARY_TYPES or status == 429 or status >= 500:
            raise ProviderUnavailable(display or "The bank connection is temporarily unavailable.")
        raise PlaidError(display or "Plaid rejected the request.", error_type=etype,
                         error_code=code, request_id=rid)

    # ------------------------------------------------------------------ link --
    def link_token(self, user_id: str, *, access_token: str | None = None, kind: str = "banks",
                   webhook_url: str | None = None, redirect_uri: str | None = None,
                   add_products: list[str] | None = None) -> str:
        body: dict[str, Any] = {
            "client_name": self._client_name,
            "user": {"client_user_id": user_id},
            "country_codes": ["US"],
            "language": "en",
        }
        if access_token:  # update mode: re-authenticate an existing Item
            body["access_token"] = access_token
            if add_products:  # consent to more for the same Item; its access token stays the same
                body["additional_consented_products"] = add_products
        elif kind == "investments":  # brokerage and retirement accounts don't support Transactions
            body["products"] = ["investments"]
        else:
            body["products"] = ["transactions"]
            body["transactions"] = {"days_requested": self._days}
            # Consent now, billed only when /liabilities/get is called (cards and loans have it).
            body["additional_consented_products"] = ["liabilities"]
        if webhook_url or self._webhook:
            body["webhook"] = webhook_url or self._webhook
        if redirect_uri:  # must be listed under Allowed redirect URIs in the Plaid Dashboard
            body["redirect_uri"] = redirect_uri
        return self._post("/link/token/create", body)["link_token"]

    def exchange(self, public_token: str) -> LinkedItem:
        ex = self._post("/item/public_token/exchange", {"public_token": public_token})
        access_token, item_id = ex["access_token"], ex["item_id"]
        try:
            item = self._post("/item/get", {"access_token": access_token}).get("item") or {}
        except Exception:
            # The Item exists (and is billed) from here on, and nobody will store its token: remove it.
            try:
                self.remove(access_token)
            except Exception as e:
                log_event(logger, logging.WARNING, "plaid_orphan_remove_failed", item_id=item_id,
                          exc=type(e).__name__)
            raise
        inst_id = item.get("institution_id")
        name = item.get("institution_name")
        if inst_id and not name:
            try:
                inst = self._post("/institutions/get_by_id",
                                  {"institution_id": inst_id, "country_codes": ["US"]})
                name = (inst.get("institution") or {}).get("name")
            except ProviderError:
                name = None
        return LinkedItem(access_token=access_token, item_id=item_id,
                          institution_id=inst_id, institution_name=name or "Bank")

    def remove(self, access_token: str) -> None:
        self._post("/item/remove", {"access_token": access_token})

    # ----------------------------------------------------- investments, debts --
    def holdings(self, access_token: str) -> HoldingsBatch:
        data = self._post("/investments/holdings/get", {"access_token": access_token})
        out = HoldingsBatch(accounts=[_account(a) for a in data.get("accounts") or []])
        for s in data.get("securities") or []:
            cur = _currency(s)
            out.securities.append(ProviderSecurity(
                security_id=s["security_id"], name=s.get("name") or s.get("ticker_symbol") or "Security",
                ticker=s.get("ticker_symbol"), type=s.get("type"), close_price_minor=to_minor(s.get("close_price"), cur),
                currency=cur))
        for h in data.get("holdings") or []:
            cur = _currency(h)
            out.holdings.append(ProviderHolding(
                provider_account_id=h["account_id"], security_id=h["security_id"],
                quantity=str(Decimal(str(h.get("quantity") or 0))), price_minor=to_minor(h.get("institution_price"), cur),
                value_minor=to_minor(h.get("institution_value"), cur), cost_basis_minor=to_minor(h.get("cost_basis"), cur),
                currency=cur))
        return out

    def liabilities(self, access_token: str) -> tuple[list[ProviderAccount], list[ProviderLiability]]:
        data = self._post("/liabilities/get", {"access_token": access_token})
        accounts = [_account(a) for a in data.get("accounts") or []]
        cur_of = {a.provider_account_id: a.currency for a in accounts}
        out: list[ProviderLiability] = []
        lia = data.get("liabilities") or {}
        for c in lia.get("credit") or []:
            cur = cur_of.get(c["account_id"], "USD")
            purchase = next((a for a in c.get("aprs") or [] if a.get("apr_type") == "purchase_apr"), None)
            out.append(ProviderLiability(
                c["account_id"], "credit", _rate((purchase or {}).get("apr_percentage")),
                to_minor(c.get("minimum_payment_amount"), cur), c.get("next_payment_due_date"),
                to_minor(c.get("last_statement_balance"), cur), to_minor(c.get("last_payment_amount"), cur),
                c.get("last_payment_date"), {k: c.get(k) for k in ("aprs", "is_overdue", "last_statement_issue_date")},
                _iso_date(c.get("last_statement_issue_date"))))
        for m in lia.get("mortgage") or []:
            cur = cur_of.get(m["account_id"], "USD")
            out.append(ProviderLiability(
                m["account_id"], "mortgage", _rate((m.get("interest_rate") or {}).get("percentage")),
                to_minor(m.get("next_monthly_payment"), cur), m.get("next_payment_due_date"), None,
                to_minor(m.get("last_payment_amount"), cur), m.get("last_payment_date"),
                {k: m.get(k) for k in ("interest_rate", "loan_term", "loan_type_description", "maturity_date",
                                       "origination_date", "origination_principal_amount", "escrow_balance",
                                       "has_pmi", "past_due_amount", "ytd_interest_paid", "ytd_principal_paid")}))
        for s in lia.get("student") or []:
            cur = cur_of.get(s["account_id"], "USD")
            out.append(ProviderLiability(
                s["account_id"], "student", _rate(s.get("interest_rate_percentage")),
                to_minor(s.get("minimum_payment_amount"), cur), s.get("next_payment_due_date"),
                to_minor(s.get("last_statement_balance"), cur), to_minor(s.get("last_payment_amount"), cur),
                s.get("last_payment_date"),
                {k: s.get(k) for k in ("loan_name", "expected_payoff_date", "is_overdue", "outstanding_interest_amount",
                                       "repayment_plan", "ytd_interest_paid", "ytd_principal_paid")},
                _iso_date(s.get("last_statement_issue_date"))))
        return accounts, out

    def set_webhook(self, access_token: str, url: str) -> None:
        self._post("/item/webhook/update", {"access_token": access_token, "webhook": url})

    def refresh(self, access_token: str) -> None:
        self._post("/transactions/refresh", {"access_token": access_token})

    def webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        """The JWK for verifying a webhook's ``Plaid-Verification`` JWT (see webhooks.py)."""
        return self._post("/webhook_verification_key/get", {"key_id": key_id})["key"]

    def sandbox_fire_webhook(self, access_token: str, webhook_code: str = "SYNC_UPDATES_AVAILABLE",
                             webhook_type: str = "TRANSACTIONS") -> None:
        if self.env != "sandbox":
            raise RuntimeError("sandbox_fire_webhook is only available in the sandbox")
        self._post("/sandbox/item/fire_webhook", {"access_token": access_token,
                                                  "webhook_code": webhook_code, "webhook_type": webhook_type})

    def sandbox_public_token(self, institution_id: str = "ins_109508") -> str:
        """Sandbox only: create an Item without the Link UI (ins_109508 = First Platypus Bank)."""
        if self.env != "sandbox":
            raise RuntimeError("sandbox_public_token is only available in the sandbox")
        return self._post("/sandbox/public_token/create",
                          {"institution_id": institution_id,
                           "initial_products": ["transactions"]})["public_token"]

    # ------------------------------------------------------------------ sync --
    def sync(self, access_token: str, cursor: str | None) -> SyncBatch:
        for _ in range(MAX_PAGINATION_RESTARTS + 1):
            try:
                batch = self._sync_pages(access_token, cursor)
            except _MutationDuringPagination:
                # Plaid's rule: discard the partial pages and restart from the original cursor.
                log_event(logger, logging.INFO, "plaid_sync_restart")
                continue
            listed = {a.provider_account_id: a for a in batch.accounts}
            for a in self._post("/accounts/get", {"access_token": access_token}).get("accounts") or []:
                acct = _account(a)
                listed[acct.provider_account_id] = acct
            batch.accounts = list(listed.values())
            return batch
        raise ProviderUnavailable("The bank's data kept changing during sync. Try again shortly.")

    def _sync_pages(self, access_token: str, cursor: str | None) -> SyncBatch:
        batch = SyncBatch()
        accounts: dict[str, ProviderAccount] = {}
        page_cursor = cursor
        for _ in range(MAX_SYNC_PAGES):
            body: dict[str, Any] = {"access_token": access_token, "count": SYNC_PAGE_SIZE,
                                    "options": {"include_personal_finance_category": True}}
            if page_cursor:
                body["cursor"] = page_cursor
            page = self._post("/transactions/sync", body)
            for a in page.get("accounts") or []:
                acct = _account(a)
                accounts[acct.provider_account_id] = acct
            batch.added.extend(_txn(t) for t in page.get("added") or [])
            batch.modified.extend(_txn(t) for t in page.get("modified") or [])
            batch.removed.extend(RemovedTxn(r["transaction_id"], r.get("account_id"))
                                 for r in page.get("removed") or [])
            page_cursor = page.get("next_cursor") or page_cursor
            if not page.get("has_more"):
                batch.accounts = list(accounts.values())
                batch.next_cursor = page_cursor
                batch.update_status = page.get("transactions_update_status")
                return batch
        raise ProviderUnavailable("Too many changes to sync at once. Try again shortly.")
