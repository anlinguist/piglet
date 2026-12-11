"""Settings loaded from the environment (systemd EnvironmentFile in production).

The CLI needs only the data and Plaid settings. The server additionally calls
``require_server()``, which validates the public URL and Google sign-in settings.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _demo_mode(raw: str) -> str:
    """DEMO_ENABLED: 'open' (or true/1/yes/on, or unset), 'list', or 'off' (or false/0/no)."""
    v = raw.strip().lower()
    if v in {"", "open", "1", "true", "yes", "on"}:
        return "open"
    if v in {"off", "0", "false", "no"}:
        return "off"
    if v == "list":
        return "list"
    raise RuntimeError("DEMO_ENABLED must be open (or true), list, or off (or false)")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    gcp_project: str
    fernet_key_secret_name: str
    plaid_env: str
    plaid_client_id: str
    plaid_secret_name: str
    plaid_webhook_url_override: str | None
    fake_plaid: bool
    # Server
    public_base_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8002
    google_client_id: str = ""
    google_client_secret_name: str = ""
    session_ttl_seconds: int = 90 * 24 * 3600
    dev_no_auth_email: str | None = None
    # Who may sign in besides people with a pending invite or a space: emails, or "*" for anyone.
    allowed_emails: frozenset[str] = frozenset()
    poll_interval_hours: int = 24
    # Agent
    anthropic_api_key_secret_name: str = ""
    agent_model: str = "claude-opus-5-5"
    agent_effort: str = "medium"
    classifier_model: str = "claude-opus-5-5"
    classifier_effort: str = "low"
    daily_token_budget: int = 2_000_000
    # Demo spaces (demo.py), from DEMO_ENABLED: 'open' (true, the default): anyone with a verified
    # Google account may sign in and try Piglet in a space of made-up data; 'list': only people on
    # the access list (access.py, either level) or ALLOWED_EMAILS; 'off' (false): no demos. With
    # demos on, creating a real space needs full access; off, as before demos. People in a space or
    # with a live invite can sign in in every mode (spaces.may_use_app).
    demo_mode: str = "open"
    demo_agent_model: str = "claude-haiku-5-5"  # the agent and the reply classifier in demo spaces
    # Web Push and proactive summaries and alerts
    vapid_private_key_secret_name: str = ""
    vapid_subject: str = ""
    proactive_enabled: bool = True
    # Passkey step-up before sensitive actions (passkeys.py). Off automatically with DEV_NO_AUTH_EMAIL.
    passkeys_required: bool = True
    # Where banks' own sign-in pages (OAuth) return to: '' derives {PUBLIC_BASE_URL}/app/oauth
    # (https only), 'none' turns it off. Must be in the Plaid Dashboard's Allowed redirect URIs.
    plaid_redirect_uri_override: str = ""
    # Who to contact about privacy (an email address), shown in the privacy policy (privacy.py).
    privacy_contact: str = ""
    # Invite emails (mailer.py): sender ("Name <addr>") and the Resend template alias. Without a
    # sender or a key, invites still work and people find them when they sign in.
    invite_email_from: str = ""
    invite_template: str = "piglet-invite"
    resend_api_key_secret_name: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.environ.get("DATA_DIR", "./data")).resolve()
        plaid_env = os.environ.get("PLAID_ENV", "sandbox").strip()
        if plaid_env not in ("sandbox", "production"):
            raise RuntimeError("PLAID_ENV must be 'sandbox' or 'production'")
        fake = _bool("PIGLET_FAKE_PLAID")
        if fake and plaid_env == "production":
            raise RuntimeError("PIGLET_FAKE_PLAID can't be used with PLAID_ENV=production")
        webhook = os.environ.get("PLAID_WEBHOOK_URL", "").strip() or None
        if webhook and not webhook.startswith("https://"):
            raise RuntimeError("PLAID_WEBHOOK_URL must be an https URL")
        return cls(
            data_dir=data_dir,
            db_path=Path(os.environ.get("PIGLET_DB", str(data_dir / "piglet.sqlite3"))),
            gcp_project=os.environ.get("GCP_PROJECT", "").strip(),
            fernet_key_secret_name=os.environ.get("PIGLET_FERNET_KEY_SECRET_NAME", "").strip(),
            plaid_env=plaid_env,
            plaid_client_id=os.environ.get("PLAID_CLIENT_ID", "").strip(),
            plaid_secret_name=os.environ.get("PLAID_SECRET_NAME", "").strip(),
            plaid_webhook_url_override=webhook,
            fake_plaid=fake,
            public_base_url=os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/"),
            host=os.environ.get("HOST", "127.0.0.1").strip(),
            port=_int("PORT", 8002),
            google_client_id=os.environ.get("GOOGLE_CLIENT_ID", "").strip(),
            google_client_secret_name=os.environ.get("GOOGLE_CLIENT_SECRET_NAME", "").strip(),
            session_ttl_seconds=_int("SESSION_TTL_DAYS", 90) * 86400,
            dev_no_auth_email=os.environ.get("DEV_NO_AUTH_EMAIL", "").strip().lower() or None,
            allowed_emails=frozenset(e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",")
                                     if e.strip()),
            poll_interval_hours=_int("POLL_INTERVAL_HOURS", 24),
            anthropic_api_key_secret_name=os.environ.get("ANTHROPIC_API_KEY_SECRET_NAME", "").strip(),
            agent_model=os.environ.get("AGENT_MODEL", "claude-opus-5-5").strip(),
            agent_effort=os.environ.get("AGENT_EFFORT", "medium").strip(),
            classifier_model=os.environ.get("CLASSIFIER_MODEL", "claude-opus-5-5").strip(),
            classifier_effort=os.environ.get("CLASSIFIER_EFFORT", "low").strip(),
            daily_token_budget=_int("DAILY_TOKEN_BUDGET", 2_000_000),
            demo_mode=_demo_mode(os.environ.get("DEMO_ENABLED", "")),
            demo_agent_model=os.environ.get("DEMO_AGENT_MODEL", "").strip() or "claude-haiku-5-5",
            vapid_private_key_secret_name=os.environ.get("VAPID_PRIVATE_KEY_SECRET_NAME", "").strip(),
            vapid_subject=os.environ.get("VAPID_SUBJECT", "").strip(),
            proactive_enabled=_bool("PROACTIVE_ENABLED", True),
            passkeys_required=_bool("PASSKEYS_REQUIRED", True),
            privacy_contact=os.environ.get("PRIVACY_CONTACT", "").strip(),
            plaid_redirect_uri_override=os.environ.get("PLAID_REDIRECT_URI", "").strip(),
            invite_email_from=os.environ.get("INVITE_EMAIL_FROM", "").strip(),
            invite_template=os.environ.get("INVITE_TEMPLATE", "piglet-invite").strip(),
            resend_api_key_secret_name=os.environ.get("RESEND_API_KEY_SECRET_NAME", "").strip(),
        )

    def require_server(self) -> None:
        base = self.public_base_url
        if not base:
            raise RuntimeError("PUBLIC_BASE_URL is required")
        parsed = urlparse(base)
        if parsed.scheme != "https" and not self.is_local:
            raise RuntimeError("PUBLIC_BASE_URL must be https (except localhost)")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise RuntimeError("PUBLIC_BASE_URL must be a bare origin")
        if self.dev_no_auth_email and not (self.is_local and self.host in {"127.0.0.1", "localhost"}):
            raise RuntimeError("DEV_NO_AUTH_EMAIL needs a localhost PUBLIC_BASE_URL and HOST=127.0.0.1")
        if not self.dev_no_auth_email and not self.google_client_id:
            raise RuntimeError("GOOGLE_CLIENT_ID is required (or DEV_NO_AUTH_EMAIL for local dev)")
        for name, effort in (("AGENT_EFFORT", self.agent_effort), ("CLASSIFIER_EFFORT", self.classifier_effort)):
            if effort not in ("low", "medium", "high", "xhigh", "max"):
                raise RuntimeError(f"{name} must be low, medium, high, xhigh or max")
        if self.poll_interval_hours < 1:
            raise RuntimeError("POLL_INTERVAL_HOURS must be at least 1")

    @property
    def demo_enabled(self) -> bool:
        """Demo spaces exist for someone (open to all, or to the access list)."""
        return self.demo_mode != "off"

    @property
    def is_local(self) -> bool:
        return urlparse(self.public_base_url).hostname in {"localhost", "127.0.0.1"}

    @property
    def is_https(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def google_callback_url(self) -> str:
        return f"{self.public_base_url}/app/auth/google/callback"

    @property
    def plaid_redirect_uri(self) -> str | None:
        """Where Plaid Link's OAuth flow returns (the app reopens Link there)."""
        o = self.plaid_redirect_uri_override
        if o.lower() == "none":
            return None
        if o:
            return o
        return f"{self.public_base_url}/app/oauth" if self.is_https else None

    @property
    def plaid_webhook_url(self) -> str | None:
        """Where Plaid sends webhooks: the override, else this server (https only)."""
        if self.plaid_webhook_url_override:
            return self.plaid_webhook_url_override
        return f"{self.public_base_url}/plaid/webhook" if self.is_https else None
