"""An in-memory provider for tests and local UI work (``PIGLET_FAKE_PLAID=1``).

Tests script it directly: queue batches per access token, or set ``fail_with``.
"""

from __future__ import annotations

import secrets

from .base import BankProvider, HoldingsBatch, LinkedItem, ProviderAccount, ProviderError, ProviderLiability, SyncBatch


class FakeProvider(BankProvider):
    name = "fake"

    def __init__(self) -> None:
        self.items: dict[str, LinkedItem] = {}
        self.pending: dict[str, list[SyncBatch]] = {}
        self.cursors_seen: list[str | None] = []
        self.removed: list[str] = []
        self.fail_with: Exception | None = None
        self._next_institution = "Fake Bank"
        self.last_link: dict[str, str | None] = {}
        self.webhooks: dict[str, str] = {}
        self.refreshed: list[str] = []
        # Investments and card/loan terms, per access token (set by tests).
        self.holdings_for: dict[str, HoldingsBatch] = {}
        self.liabilities_for: dict[str, tuple[list[ProviderAccount], list[ProviderLiability]]] = {}

    def will_link(self, institution_name: str) -> None:
        self._next_institution = institution_name

    def link_token(self, user_id: str, *, access_token: str | None = None, kind: str = "banks",
                   webhook_url: str | None = None, redirect_uri: str | None = None,
                   add_products: list[str] | None = None) -> str:
        self.last_link = {"user_id": user_id, "access_token": access_token, "webhook_url": webhook_url,
                          "redirect_uri": redirect_uri, "kind": kind,
                          "add_products": add_products}
        return "link-fake-" + secrets.token_hex(4)

    def exchange(self, public_token: str) -> LinkedItem:
        item = LinkedItem(access_token="access-fake-" + secrets.token_hex(8),
                          item_id="item-" + secrets.token_hex(6), institution_id="ins_fake",
                          institution_name=self._next_institution)
        self.items[item.access_token] = item
        self.pending[item.access_token] = []
        return item

    def queue(self, access_token: str, batch: SyncBatch) -> None:
        self.pending.setdefault(access_token, []).append(batch)

    def sync(self, access_token: str, cursor: str | None) -> SyncBatch:
        self.cursors_seen.append(cursor)
        if self.fail_with is not None:
            raise self.fail_with
        queue = self.pending.get(access_token, [])
        if not queue:
            return SyncBatch(next_cursor=cursor)
        batch = queue.pop(0)
        if batch.next_cursor is None:
            batch.next_cursor = f"c{len(self.cursors_seen)}"
        return batch

    def remove(self, access_token: str) -> None:
        self.removed.append(access_token)

    def refresh(self, access_token: str) -> None:
        self.refreshed.append(access_token)

    def holdings(self, access_token: str) -> HoldingsBatch:
        if access_token not in self.holdings_for:
            raise ProviderError("investments aren't available for this connection")
        return self.holdings_for[access_token]

    def liabilities(self, access_token: str) -> tuple[list[ProviderAccount], list[ProviderLiability]]:
        if access_token not in self.liabilities_for:
            raise ProviderError("liabilities aren't available for this connection")
        return self.liabilities_for[access_token]

    def set_webhook(self, access_token: str, url: str) -> None:
        self.webhooks[access_token] = url
