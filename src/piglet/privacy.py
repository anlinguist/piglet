"""The privacy policy, consent to it, and what it promises about retention.

* **The policy** is ``privacy.html`` (served at ``/app/privacy`` without signing in). The
  operator's contact address comes from ``PRIVACY_CONTACT``, so no deployment's details are
  in the repository. ``POLICY_VERSION`` is its date; change it when the policy changes in a
  way people should agree to again.
* **Consent**: the app asks before anything is collected (first-run setup comes after it),
  and the server records who agreed to which version. Creating or joining a space and
  connecting a bank refuse with 403 ``{"code": "consent_required"}`` until then.
* **Deleting an account** is ``purge.delete_account``.
"""

from __future__ import annotations

import html
import sqlite3
from pathlib import Path
from typing import Any

from .db import now, transaction

POLICY_VERSION = "2026-10-16"
TEMPLATE = Path(__file__).parent / "privacy.html"
TERMS = Path(__file__).parent / "terms.html"
LANDING = Path(__file__).parent / "landing.html"  # the public home page, filled in the same way


class ConsentRequired(Exception):
    def __init__(self) -> None:
        super().__init__("Please agree to Piglet's privacy policy first.")


def status(db: sqlite3.Connection, user_id: str) -> dict[str, Any]:
    row = db.execute("SELECT privacy_version FROM users WHERE id = ?", (user_id,)).fetchone()
    return {"version": POLICY_VERSION, "accepted": bool(row and row["privacy_version"] == POLICY_VERSION),
            "url": "/app/privacy"}


def accept(db: sqlite3.Connection, user_id: str, version: object) -> None:
    if version != POLICY_VERSION:
        raise ValueError("that isn't the current privacy policy; reload and try again")
    with transaction(db):
        db.execute("UPDATE users SET privacy_version = ?, privacy_accepted_at = ? WHERE id = ?",
                   (POLICY_VERSION, now(), user_id))


def require(db: sqlite3.Connection, user_id: str) -> None:
    if not status(db, user_id)["accepted"]:
        raise ConsentRequired()


def page(contact: str, template: Path = TEMPLATE) -> str:
    """The policy (or, with ``TERMS``, the terms of service) as a standalone page. ``contact`` is
    an email address (or any text). Agreeing to one version covers both."""
    c = contact.strip()
    if "@" in c and " " not in c:
        # email_off: Cloudflare would otherwise obfuscate it behind a script the CSP blocks.
        reach = f'<!--email_off--><a href="mailto:{html.escape(c)}">{html.escape(c)}</a><!--/email_off-->'
    elif c:
        reach = html.escape(c)
    else:
        reach = "the person who runs this Piglet"
    return (template.read_text().replace("{{contact}}", reach)
            .replace("{{version}}", html.escape(POLICY_VERSION)))
