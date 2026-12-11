"""Builds the long-lived service objects from settings (shared by the CLI and the server)."""

from __future__ import annotations

from .config import Settings
from .crypto import CredentialBox
from .providers.base import BankProvider
from .secrets import get_secret


class ConfigError(RuntimeError):
    pass


def make_provider(s: Settings) -> BankProvider:
    if s.fake_plaid:
        from .providers.fake import FakeProvider
        return FakeProvider()
    from .providers.plaid import PlaidProvider
    if not s.plaid_client_id:
        raise ConfigError("PLAID_CLIENT_ID is not set")
    secret = get_secret(s.plaid_secret_name, "PLAID_SECRET", s.gcp_project)
    return PlaidProvider(s.plaid_client_id, secret, env=s.plaid_env)


def make_box(s: Settings) -> CredentialBox:
    return CredentialBox(get_secret(s.fernet_key_secret_name, "PIGLET_FERNET_KEY", s.gcp_project))
