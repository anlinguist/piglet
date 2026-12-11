"""Invite emails through Resend, using a template stored there (alias ``INVITE_TEMPLATE``).

The template takes INVITER_NAME, SPACE_NAME, INVITED_EMAIL and APP_URL. Resend substitutes
``{{{VAR}}}`` without escaping, and names are typed by people, so values are HTML-escaped here;
the subject is sent separately as plain text. Delivery is best effort: the invite already exists
in the app, so a failed send is logged (without the address) and reported to the caller.
"""

from __future__ import annotations

import html
import logging

import httpx2

from .logs import log_event

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"


class Mailer:
    def __init__(self, api_key: str, sender: str, template: str, *, http: httpx2.Client | None = None) -> None:
        self._key = api_key
        self._sender = sender
        self._template = template
        self._http = http or httpx2.Client(timeout=10, follow_redirects=False)

    def send_invite(self, *, invite_id: str, to: str, inviter: str, space: str, app_url: str) -> bool:
        """Email one invite. Blocking: call off the event loop. Retries of the same invite within
        a day are deduplicated by Resend (the idempotency key is the invite id)."""
        subject = " ".join(f"{inviter} wants to share {space} with you on Piglet".split())
        body = {
            "from": self._sender,
            "to": [to],
            "subject": subject[:200],
            "template": {"id": self._template, "variables": {
                "INVITER_NAME": html.escape(inviter), "SPACE_NAME": html.escape(space),
                "INVITED_EMAIL": html.escape(to), "APP_URL": html.escape(app_url)}},
        }
        try:
            r = self._http.post(RESEND_URL, json=body, headers={
                "Authorization": f"Bearer {self._key}", "Idempotency-Key": f"invite/{invite_id}"})
        except httpx2.HTTPError as e:
            log_event(logger, logging.WARNING, "invite_email_failed", invite_id=invite_id, error=type(e).__name__)
            return False
        if r.status_code >= 300:
            log_event(logger, logging.WARNING, "invite_email_failed", invite_id=invite_id, status=r.status_code)
            return False
        log_event(logger, logging.INFO, "invite_email_sent", invite_id=invite_id)
        return True
