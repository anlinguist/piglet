"""The bank-data provider interface. Sync and tools depend only on this.

Providers return already-normalized data: money in integer minor units with
negative = money out of the account (Piglet's convention), dates as 'YYYY-MM-DD'.
``ProviderError`` messages are safe to show to users; nothing else is.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ProviderError(Exception):
    """A provider failure with a user-safe message."""


class ReauthRequired(ProviderError):
    """The bank needs the user to log in again (Plaid ITEM_LOGIN_REQUIRED)."""


class ProviderUnavailable(ProviderError):
    """Temporary: the provider or institution is down or rate-limiting. Retry later."""


@dataclass(frozen=True)
class LinkedItem:
    access_token: str
    item_id: str
    institution_id: str | None
    institution_name: str


@dataclass(frozen=True)
class ProviderAccount:
    provider_account_id: str
    name: str
    official_name: str | None
    mask: str | None
    type: str          # depository | credit | loan | investment | other
    subtype: str | None
    currency: str
    current_minor: int | None
    available_minor: int | None
    limit_minor: int | None


@dataclass(frozen=True)
class ProviderTxn:
    provider_txn_id: str
    provider_account_id: str
    date: str
    authorized_date: str | None
    pending: bool
    pending_provider_txn_id: str | None
    amount_minor: int  # negative = money out
    currency: str
    description: str
    merchant_name: str | None
    category_primary: str | None
    category_detailed: str | None


@dataclass(frozen=True)
class RemovedTxn:
    provider_txn_id: str
    provider_account_id: str | None


@dataclass(frozen=True)
class ProviderSecurity:
    security_id: str
    name: str
    ticker: str | None
    type: str | None           # equity, etf, mutual fund, fixed income, cash, cryptocurrency, ...
    close_price_minor: int | None
    currency: str


@dataclass(frozen=True)
class ProviderHolding:
    provider_account_id: str
    security_id: str
    quantity: str              # a decimal string (shares can be fractional)
    price_minor: int | None
    value_minor: int | None
    cost_basis_minor: int | None
    currency: str


@dataclass
class HoldingsBatch:
    """An investment Item's accounts (with balances), positions and the securities they hold."""
    accounts: list[ProviderAccount] = field(default_factory=list)
    holdings: list[ProviderHolding] = field(default_factory=list)
    securities: list[ProviderSecurity] = field(default_factory=list)


@dataclass(frozen=True)
class ProviderLiability:
    """A card's or loan's terms. Money in minor units; ``details`` keeps the rest as sent."""
    provider_account_id: str
    kind: str                  # credit | mortgage | student
    apr_percent: float | None  # purchase APR for a card, the interest rate for a loan
    minimum_payment_minor: int | None
    next_payment_due_date: str | None
    last_statement_balance_minor: int | None
    last_payment_minor: int | None
    last_payment_date: str | None
    details: dict
    last_statement_date: str | None = None  # the last statement's issue date (cards and student loans)


@dataclass
class SyncBatch:
    accounts: list[ProviderAccount] = field(default_factory=list)
    added: list[ProviderTxn] = field(default_factory=list)
    modified: list[ProviderTxn] = field(default_factory=list)
    removed: list[RemovedTxn] = field(default_factory=list)
    next_cursor: str | None = None
    # Provider readiness, e.g. Plaid's NOT_READY / INITIAL_UPDATE_COMPLETE / HISTORICAL_UPDATE_COMPLETE.
    update_status: str | None = None


class BankProvider(ABC):
    name: str

    @abstractmethod
    def link_token(self, user_id: str, *, access_token: str | None = None, kind: str = "banks",
                   webhook_url: str | None = None, redirect_uri: str | None = None,
                   add_products: list[str] | None = None) -> str:
        """A token for the client-side Link flow (``kind``: "banks" for transactions with consent to
        card and loan details, "investments" for brokerage and retirement accounts). With
        ``access_token``: update mode (reauth), also asking consent for ``add_products`` (a bank
        linked before card and loan details were asked for).
        ``redirect_uri``: where a bank's own sign-in page (OAuth) sends the person back to."""

    @abstractmethod
    def exchange(self, public_token: str) -> LinkedItem:
        """Trade Link's public token for a long-lived access token."""

    @abstractmethod
    def sync(self, access_token: str, cursor: str | None) -> SyncBatch:
        """Everything that changed since ``cursor`` (all history when None)."""

    @abstractmethod
    def remove(self, access_token: str) -> None:
        """Revoke the access token at the provider."""

    def set_webhook(self, access_token: str, url: str) -> None:
        """Point an existing connection's webhooks at ``url``. Optional."""

    def holdings(self, access_token: str) -> HoldingsBatch:
        """Investment positions (Items linked for investments)."""
        raise ProviderError("investments aren't available for this connection")

    def liabilities(self, access_token: str) -> tuple[list[ProviderAccount], list[ProviderLiability]]:
        """Card and loan terms (Items that consented to liabilities)."""
        raise ProviderError("liabilities aren't available for this connection")

    def refresh(self, access_token: str) -> None:
        """Ask the provider to fetch new transactions from the bank now (it reports them as
        usual, by webhook, when it has). Optional; billed per call on Plaid."""
