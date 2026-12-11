"""``piglet-admin``: operator commands, run on the server (or locally against the sandbox).

    piglet-admin init
    piglet-admin create-space --name "Riveras" --owner-email a@x.com --owner-name Alex
    piglet-admin invite --by a@x.com --email s@x.com
    piglet-admin accept --email s@x.com --name Sam            # stand-in for tapping Join in the app
    piglet-admin sandbox-link --email a@x.com                 # Plaid sandbox Item, no Link UI
    piglet-admin sync [--connection conn_...]
    piglet-admin accounts --email a@x.com [--shared]
    piglet-admin spending --email a@x.com --from 2026-09-01 --to 2026-09-30 [--by merchant] [--shared]
    piglet-admin visibility --email a@x.com --account acct_... --set private
    piglet-admin set-webhooks                                 # point every connection at PUBLIC_BASE_URL/plaid/webhook
    piglet-admin fire-webhook --connection conn_... [--code SYNC_UPDATES_AVAILABLE]   # sandbox only
    piglet-admin access add s@x.com [--demo] [--note "Sam, beta"]   # who may sign in (access.py)
    piglet-admin access remove s@x.com
    piglet-admin access list

``--shared`` shows what Piglet would see in a shared thread instead of the user's private view.
Commands that act in a space take ``--space`` (an id or exact name) when the user is in several.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from . import access, queries
from .config import Settings
from .db import connect, migrate
from .devenv import load_env_file
from .spaces import (
    accept_invites_for, create_space, create_user, invite, may_use_app, set_account_visibility, space_summaries,
    user_by_email,
)
from .logs import setup_logging
from .scope import Audience, scope_for
from .services import ConfigError, make_box, make_provider
from .sync import add_fake_purchase, link_connection, sync_connection


def _provider(s: Settings):
    try:
        return make_provider(s)
    except ConfigError as e:
        sys.exit(str(e))


_box = make_box


def _user_and_space(db, email: str, space: str | None = None):
    user = user_by_email(db, email)
    if user is None:
        sys.exit(f"no user {email}")
    spaces = space_summaries(db, user.id)
    if not spaces:
        sys.exit(f"{email} isn't in a space")
    if space is None:
        if len(spaces) > 1:
            sys.exit(f"{email} is in several spaces; pass --space ({', '.join(str(x['name']) for x in spaces)})")
        return user, spaces[0]["id"]
    match = [x["id"] for x in spaces if space in (x["id"], x["name"])]
    if len(match) != 1:
        sys.exit(f"{email} has no single space called {space!r}")
    return user, match[0]


def _scope(db, email: str, shared: bool, space: str | None):
    user, sid = _user_and_space(db, email, space)
    return scope_for(db, Audience(sid, None if shared else user.id))


def _print(rows) -> None:
    print(json.dumps(rows, indent=2, default=str))


def _access(db, s: Settings, args) -> None:
    try:
        if args.access_cmd == "add":
            level = "demo" if args.demo else "full"
            new = access.grant(db, args.email, level, args.note)
            print(f"{'added' if new else 'updated'}: {access.normalize(args.email)} ({level})")
            if level == "demo" and s.demo_mode == "off":
                print("note: DEMO_ENABLED is off, so a demo grant doesn't let anyone in")
        elif args.access_cmd == "remove":
            email = access.normalize(args.email)
            if not access.revoke(db, email):
                sys.exit(f"{email} isn't on the access list")
            user = user_by_email(db, email)
            # Takes effect on their next request; say if something else still lets them in.
            if user is not None and may_use_app(db, user, s.allowed_emails, s.demo_mode):
                print(f"removed: {email} (still signs in: ALLOWED_EMAILS, a space, an invite or DEMO_ENABLED=open)")
            else:
                print(f"removed: {email} (signed out on their next request)")
        else:
            rows = access.grants(db)
            print(f"demo mode: {s.demo_mode}; ALLOWED_EMAILS: {', '.join(sorted(s.allowed_emails)) or '(none)'}")
            for r in rows:
                day = datetime.fromtimestamp(r["granted_at"]).strftime("%Y-%m-%d")
                print(f"{r['email']}\t{r['level']}\t{day}" + (f"\t{r['note']}" if r["note"] else ""))
            if not rows:
                print("(no grants)")
    except ValueError as e:
        sys.exit(str(e))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="piglet-admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    c = sub.add_parser("create-space")
    c.add_argument("--name", required=True)
    c.add_argument("--owner-email", required=True)
    c.add_argument("--owner-name", required=True)
    c.add_argument("--timezone", default="America/Los_Angeles")
    c = sub.add_parser("invite")
    c.add_argument("--by", required=True)
    c.add_argument("--email", required=True)
    c.add_argument("--space")
    c = sub.add_parser("accept")
    c.add_argument("--email", required=True)
    c.add_argument("--name", required=True)
    c = sub.add_parser("sandbox-link")
    c.add_argument("--email", required=True)
    c.add_argument("--institution", default="ins_109508")
    c.add_argument("--space")
    c = sub.add_parser("sync")
    c.add_argument("--connection")
    for name in ("accounts", "spending"):
        c = sub.add_parser(name)
        c.add_argument("--email", required=True)
        c.add_argument("--shared", action="store_true")
        c.add_argument("--space")
        if name == "spending":
            c.add_argument("--from", dest="date_from", required=True)
            c.add_argument("--to", dest="date_to", required=True)
            c.add_argument("--by", dest="group_by", default="category")
    sub.add_parser("set-webhooks")
    c = sub.add_parser("fire-webhook")
    c.add_argument("--connection", required=True)
    c.add_argument("--code", default="SYNC_UPDATES_AVAILABLE")
    c.add_argument("--type", dest="webhook_type", default="TRANSACTIONS")
    c = sub.add_parser("fake-purchase", help="dev only: a made-up purchase, synced as if the bank sent it")
    c.add_argument("--email", required=True)
    c.add_argument("--amount", required=True, help="dollars spent, e.g. 42.50")
    c.add_argument("--merchant", default="Test purchase")
    c.add_argument("--primary", default="GENERAL_MERCHANDISE",
                   help="Plaid category, e.g. FOOD_AND_DRINK, GENERAL_MERCHANDISE, TRANSPORTATION, PERSONAL_CARE")
    c.add_argument("--account", help="account id or name (default: the first shared, in-budget bank or card)")
    c.add_argument("--date", help="YYYY-MM-DD (default: today in the space's time zone)")
    c.add_argument("--pending", action="store_true")
    c.add_argument("--space")
    c = sub.add_parser("access", help="the access list: who may sign in, and who may create real spaces")
    acc = c.add_subparsers(dest="access_cmd", required=True)
    a = acc.add_parser("add", help="add someone, or change their level (default: full)")
    a.add_argument("email")
    a.add_argument("--demo", action="store_true", help="the demo only: no real spaces")
    a.add_argument("--note")
    a = acc.add_parser("remove")
    a.add_argument("email")
    acc.add_parser("list")
    c = sub.add_parser("visibility")
    c.add_argument("--email", required=True)
    c.add_argument("--account", required=True)
    c.add_argument("--set", dest="visibility", required=True, choices=["shared", "private"])
    args = p.parse_args(argv)

    setup_logging("WARNING")
    load_env_file()
    s = Settings.from_env()
    db = connect(s.db_path)

    if args.cmd == "init":
        applied = migrate(db)
        print(f"database: {s.db_path}\napplied: {', '.join(applied) or 'nothing (up to date)'}")
        return
    migrate(db)

    if args.cmd == "create-space":
        owner = user_by_email(db, args.owner_email) or create_user(db, args.owner_email, args.owner_name,
                                                                   args.timezone)
        print(create_space(db, args.name, owner, timezone=args.timezone))
    elif args.cmd == "invite":
        user, sid = _user_and_space(db, args.by, args.space)
        print(invite(db, sid, user.id, args.email))
    elif args.cmd == "accept":
        user = user_by_email(db, args.email) or create_user(db, args.email, args.name)
        print(accept_invites_for(db, user) or "no pending invites")
    elif args.cmd == "sandbox-link":
        user, sid = _user_and_space(db, args.email, args.space)
        provider = _provider(s)
        public_token = provider.sandbox_public_token(args.institution)  # type: ignore[attr-defined]
        box = _box(s)
        conn_id = link_connection(db, provider, box, sid, user.id, public_token)
        print(conn_id)
        if s.plaid_webhook_url:
            cred = db.execute("SELECT credential_enc FROM connections WHERE id = ?", (conn_id,)).fetchone()[0]
            provider.set_webhook(box.open(cred), s.plaid_webhook_url)
        _print(sync_connection(db, provider, box, conn_id, reason="link").__dict__)
    elif args.cmd == "sync":
        provider, box = _provider(s), _box(s)
        ids = [args.connection] if args.connection else [
            r["id"] for r in db.execute("SELECT id FROM connections WHERE status != 'disconnected' AND provider != 'demo'")]
        for cid in ids:
            _print(sync_connection(db, provider, box, cid).__dict__)
    elif args.cmd == "accounts":
        _print(queries.accounts(db, _scope(db, args.email, args.shared, args.space)))
    elif args.cmd == "spending":
        _print(queries.spending(db, _scope(db, args.email, args.shared, args.space), date_from=args.date_from,
                                date_to=args.date_to, group_by=args.group_by))
    elif args.cmd == "set-webhooks":
        if not s.plaid_webhook_url:
            sys.exit("Set an https PUBLIC_BASE_URL (or PLAID_WEBHOOK_URL) first")
        provider, box = _provider(s), _box(s)
        for r in db.execute("SELECT id, credential_enc FROM connections WHERE status != 'disconnected' "
                            "AND provider != 'demo'"):  # a demo's made-up banks have no Plaid Item
            provider.set_webhook(box.open(r["credential_enc"]), s.plaid_webhook_url)
            print(f"{r['id']} -> {s.plaid_webhook_url}")
    elif args.cmd == "fire-webhook":
        provider, box = _provider(s), _box(s)
        row = db.execute("SELECT credential_enc FROM connections WHERE id = ? AND provider != 'demo'",
                         (args.connection,)).fetchone()
        if row is None:
            sys.exit("no such connection")
        provider.sandbox_fire_webhook(box.open(row["credential_enc"]), args.code, args.webhook_type)  # type: ignore[attr-defined]
        print("fired")
    elif args.cmd == "fake-purchase":
        if s.plaid_env == "production":
            sys.exit("fake-purchase is for dev (PLAID_ENV=sandbox) only")
        user, sid = _user_and_space(db, args.email, args.space)
        rows = db.execute("SELECT id, name FROM accounts WHERE space_id = ? AND type IN ('depository', 'credit') "
                          "ORDER BY visibility = 'shared' DESC, include_in_budget DESC, type = 'credit' DESC, id",
                          (sid,)).fetchall()
        if args.account:
            rows = [r for r in rows if args.account in (r["id"], r["name"])]
        if not rows:
            sys.exit("no matching bank or card account in that space")
        try:
            minor = int((Decimal(args.amount) * 100).to_integral_value())
        except InvalidOperation:
            sys.exit("--amount must be a number like 42.50")
        if minor <= 0:
            sys.exit("--amount must be more than zero")
        tz = db.execute("SELECT timezone FROM spaces WHERE id = ?", (sid,)).fetchone()[0]
        day = args.date or datetime.now(ZoneInfo(tz)).date().isoformat()
        tid = add_fake_purchase(db, rows[0]["id"], amount_minor=minor, merchant=args.merchant,
                                primary=args.primary, txn_date=day, pending=args.pending)
        cat = db.execute("SELECT c.name FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
                         "WHERE t.id = ?", (tid,)).fetchone()[0]
        print(f"{tid}: ${minor / 100:,.2f} at {args.merchant} on {rows[0]['name']} ({cat or 'Uncategorized'}). "
              "Alerts go out on the server's next minute tick.")
    elif args.cmd == "access":
        _access(db, s, args)
    elif args.cmd == "visibility":
        user = user_by_email(db, args.email)
        if user is None:
            sys.exit(f"no user {args.email}")
        set_account_visibility(db, args.account, user.id, args.visibility)
        print("ok")


if __name__ == "__main__":
    main()
