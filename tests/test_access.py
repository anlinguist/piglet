"""Who may sign in (access.py, spaces.may_use_app): the access list managed with
``piglet-admin access``, ALLOWED_EMAILS, and the demo mode (DEMO_ENABLED: open, list, off)."""

from __future__ import annotations

import json

import anyio
import httpx2
import pytest
from starlette.responses import Response

from piglet import access, cli, purge
from piglet.config import Settings
from piglet.crypto import CredentialBox, generate_key
from piglet.db import connect, migrate
from piglet.providers.fake import FakeProvider
from piglet.server import Services, build_app
from piglet.spaces import (
    accept_invites_for, create_space, create_user, invite, may_create_space, may_use_app, may_use_demo,
)
from piglet.webauth import GoogleIdentity, WebAuth, resolve_login
from piglet.worker import SyncWorker

BASE = "https://piglet.test"
OPERATOR = "op@example.com"   # in ALLOWED_EMAILS


def make(tmp_path, mode: str):
    s = Settings(data_dir=tmp_path, db_path=tmp_path / "p.sqlite3", gcp_project="", fernet_key_secret_name="",
                 plaid_env="sandbox", plaid_client_id="cid", plaid_secret_name="", plaid_webhook_url_override=None,
                 fake_plaid=True, public_base_url=BASE, google_client_id="gid",
                 allowed_emails=frozenset({OPERATOR}), demo_mode=mode)
    db = connect(s.db_path)
    migrate(db)
    provider, box = FakeProvider(), CredentialBox(generate_key())
    auth = WebAuth(s, "secret")
    app = build_app(Services(s, provider, box, auth, SyncWorker(s.db_path, provider, box), None))

    class Env:
        pass
    e = Env()
    e.s, e.db, e.provider, e.box = s, db, provider, box

    def sign_in(email: str, sub: str | None = None):
        """Sign in with Google (resolve_login, as the callback does); a session cookie, or None."""
        uid = resolve_login(db, GoogleIdentity(sub or f"g-{email}", email, True, email.split("@")[0].title(), ""),
                            s.allowed_emails, s.demo_mode)
        if uid is None:
            return None
        resp = Response()
        auth.open_session(db, uid, resp)
        cookie = next(h for h in resp.headers.getlist("set-cookie") if h.startswith(auth.session_cookie))
        name, _, value = cookie.split(";")[0].partition("=")
        return {name: value}

    def call(cookies, method, path, body=None):
        async def go():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, cookies=cookies,
                                          headers={"origin": BASE, "content-type": "application/json"}) as c:
                return await c.request(method, path, content=json.dumps(body) if body is not None else None)
        return anyio.run(go)
    e.sign_in, e.call = sign_in, call
    return e


# ---------------------------------------------------------------------- the list --

def test_grants_are_normalized_and_re_adding_updates_the_level(db):
    assert access.grant(db, "  Sam@Example.COM ", "demo", "beta  tester") is True
    assert access.level(db, "sam@example.com", frozenset()) == "demo"
    assert access.grant(db, "sam@example.com", "full") is False  # an update, not a second row
    assert [(g["email"], g["level"], g["note"]) for g in access.grants(db)] == [("sam@example.com", "full", None)]
    assert access.level(db, "SAM@example.com", frozenset()) == "full"
    assert access.level(db, "x@example.com", frozenset({"*"})) == "full"  # ALLOWED_EMAILS=* as before
    assert access.level(db, "x@example.com", frozenset()) is None
    with pytest.raises(ValueError):
        access.grant(db, "not an email")
    with pytest.raises(ValueError):
        access.grant(db, "a@example.com", "owner")
    assert access.revoke(db, "Sam@example.com") is True
    assert access.revoke(db, "sam@example.com") is False
    assert access.grants(db) == []


def test_cli_add_remove_list(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no .env here
    for k, v in {"DATA_DIR": str(tmp_path), "PIGLET_DB": str(tmp_path / "cli.sqlite3"), "PLAID_ENV": "sandbox",
                 "DEMO_ENABLED": "list", "ALLOWED_EMAILS": OPERATOR}.items():
        monkeypatch.setenv(k, v)
    cli.main(["access", "add", "Sam@Example.com", "--note", "beta"])
    cli.main(["access", "add", "pat@example.com", "--demo"])
    assert capsys.readouterr().out.splitlines() == ["added: sam@example.com (full)", "added: pat@example.com (demo)"]
    cli.main(["access", "add", "pat@example.com"])  # re-adding changes the level
    assert capsys.readouterr().out.strip() == "updated: pat@example.com (full)"
    cli.main(["access", "list"])
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"demo mode: list; ALLOWED_EMAILS: {OPERATOR}"
    assert [line.split("\t")[:2] for line in out[1:]] == [["pat@example.com", "full"], ["sam@example.com", "full"]]
    assert out[2].endswith("\tbeta")

    db = connect(tmp_path / "cli.sqlite3")
    sam = create_user(db, "sam@example.com", "Sam")
    cli.main(["access", "remove", "sam@example.com"])
    assert capsys.readouterr().out.strip() == "removed: sam@example.com (signed out on their next request)"
    olive = create_user(db, OPERATOR, "Olive")
    sid = create_space(db, "Ours", olive)
    access.grant(db, "sam@example.com")
    invite(db, sid, olive.id, "sam@example.com")
    accept_invites_for(db, sam)
    cli.main(["access", "remove", "sam@example.com"])
    assert "still signs in" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="isn't on the access list"):
        cli.main(["access", "remove", "sam@example.com"])
    with pytest.raises(SystemExit, match="invalid email"):
        cli.main(["access", "add", "nobody"])
    cli.main(["access", "remove", "pat@example.com"])
    capsys.readouterr()
    cli.main(["access", "list"])
    assert capsys.readouterr().out.splitlines()[1] == "(no grants)"


def test_the_demo_mode_setting_keeps_old_values(monkeypatch):
    monkeypatch.setenv("PLAID_ENV", "sandbox")
    for raw, mode in (("", "open"), ("true", "open"), ("1", "open"), ("open", "open"), ("list", "list"),
                      ("LIST", "list"), ("false", "off"), ("0", "off"), ("off", "off")):
        monkeypatch.setenv("DEMO_ENABLED", raw)
        s = Settings.from_env()
        assert (s.demo_mode, s.demo_enabled) == (mode, mode != "off")
    monkeypatch.setenv("DEMO_ENABLED", "sometimes")
    with pytest.raises(RuntimeError, match="DEMO_ENABLED"):
        Settings.from_env()


# --------------------------------------------------------------------- the modes --

def test_open_mode_lets_anyone_in_but_only_full_access_creates_spaces(tmp_path):
    e = make(tmp_path, "open")
    stranger = e.sign_in("new@example.com")
    assert stranger is not None
    me = e.call(stranger, "GET", "/app/api/me").json()
    assert me["demo"]["enabled"] and not me["account"]["can_create_space"]
    assert e.call(stranger, "POST", "/app/api/spaces", {"name": "Mine"}).status_code == 403
    assert e.call(stranger, "POST", "/app/api/demo", {}).status_code == 200

    access.grant(e.db, "demo@example.com", "demo")
    access.grant(e.db, "full@example.com", "full")
    demo_only, full = e.sign_in("demo@example.com"), e.sign_in("full@example.com")
    assert e.call(demo_only, "POST", "/app/api/spaces", {"name": "Nope"}).status_code == 403
    assert e.call(full, "GET", "/app/api/me").json()["account"]["can_create_space"]
    assert e.call(full, "POST", "/app/api/spaces", {"name": "Ours"}).status_code == 200
    # ALLOWED_EMAILS works as before: full access, no grant needed.
    op = e.sign_in(OPERATOR)
    assert e.call(op, "POST", "/app/api/spaces", {"name": "Operator's"}).status_code == 200


def test_list_mode_admits_only_the_list(tmp_path):
    e = make(tmp_path, "list")
    assert e.sign_in("new@example.com") is None  # not on the list: no account is made either
    assert e.db.execute("SELECT count(*) FROM users WHERE email = 'new@example.com'").fetchone()[0] == 0

    access.grant(e.db, "demo@example.com", "demo")
    demo_only = e.sign_in("demo@example.com")
    me = e.call(demo_only, "GET", "/app/api/me").json()
    assert me["demo"] == {"enabled": True, "space_id": None} and me["account"] == {"can_create_space": False}
    assert e.call(demo_only, "POST", "/app/api/demo", {}).status_code == 200
    assert e.call(demo_only, "POST", "/app/api/spaces", {"name": "Nope"}).status_code == 403

    access.grant(e.db, "full@example.com")
    full = e.sign_in("full@example.com")
    me = e.call(full, "GET", "/app/api/me").json()
    assert me["demo"]["enabled"] and me["account"]["can_create_space"]
    assert e.call(full, "POST", "/app/api/spaces", {"name": "Ours"}).status_code == 200
    op = e.sign_in(OPERATOR)
    assert e.call(op, "GET", "/app/api/me").json()["account"]["can_create_space"]


def test_off_mode_has_no_demos_and_works_as_before(tmp_path):
    e = make(tmp_path, "off")
    assert e.sign_in("new@example.com") is None
    access.grant(e.db, "demo@example.com", "demo")
    assert e.sign_in("demo@example.com") is None  # a demo grant means nothing with demos off
    access.grant(e.db, "full@example.com")
    full = e.sign_in("full@example.com")
    me = e.call(full, "GET", "/app/api/me").json()
    assert me["demo"]["enabled"] is False and me["account"]["can_create_space"]
    assert e.call(full, "POST", "/app/api/demo", {}).status_code == 404
    op = e.sign_in(OPERATOR)
    assert e.call(op, "POST", "/app/api/spaces", {"name": "Ours"}).status_code == 200


@pytest.mark.parametrize("mode", ["open", "list", "off"])
def test_members_and_invitees_get_in_in_every_mode(tmp_path, mode):
    e = make(tmp_path, mode)
    op_user = create_user(e.db, OPERATOR, "Olive")
    sid = create_space(e.db, "Ours", op_user)
    invite(e.db, sid, op_user.id, "sam@example.com")
    sam = e.sign_in("sam@example.com")  # a live invite
    assert sam is not None
    me = e.call(sam, "GET", "/app/api/me").json()
    inv = me["invites"][0]["id"]
    assert e.call(sam, "POST", f"/app/api/invites/{inv}/accept", {}).status_code == 200
    assert e.call(sam, "GET", "/app/api/me").status_code == 200  # now as a member


def test_removing_a_grant_signs_them_out_on_the_next_request(tmp_path):
    e = make(tmp_path, "list")
    access.grant(e.db, "sam@example.com", "demo")
    sam = e.sign_in("sam@example.com")
    sid = e.call(sam, "POST", "/app/api/demo", {}).json()["space_id"]
    assert e.call(sam, "GET", f"/app/api/spaces/{sid}").status_code == 200

    access.revoke(e.db, "sam@example.com")
    # The same session, next request: signed out, even though they're in their own demo.
    assert e.call(sam, "GET", "/app/api/me").status_code == 401
    assert e.call(sam, "GET", f"/app/api/spaces/{sid}").status_code == 401
    assert e.sign_in("sam@example.com") is None
    # Their demo stays (made-up data) until the 30-day sweep; adding them back gives it back.
    assert e.db.execute("SELECT kind FROM spaces WHERE id = ?", (sid,)).fetchone()["kind"] == "demo"
    access.grant(e.db, "sam@example.com", "demo")
    assert e.call(sam, "GET", "/app/api/me").json()["demo"]["space_id"] == sid


def test_removing_a_grant_keeps_someone_something_else_admits(tmp_path):
    e = make(tmp_path, "list")
    access.grant(e.db, "sam@example.com", "full")
    sam_cookie = e.sign_in("sam@example.com")
    sid = e.call(sam_cookie, "POST", "/app/api/spaces", {"name": "Sam's"}).json()["space_id"]
    access.revoke(e.db, "sam@example.com")
    # In a real space: still signed in, but no longer creates spaces.
    assert e.call(sam_cookie, "GET", f"/app/api/spaces/{sid}").status_code == 200
    me = e.call(sam_cookie, "GET", "/app/api/me").json()
    assert me["account"]["can_create_space"] is False and me["demo"]["enabled"] is False
    assert e.call(sam_cookie, "POST", "/app/api/spaces", {"name": "Another"}).status_code == 403
    # ALLOWED_EMAILS needs no grant at all, and removing a grant that isn't there changes nothing.
    op = e.sign_in(OPERATOR)
    assert not access.revoke(e.db, OPERATOR)
    assert e.call(op, "GET", "/app/api/me").status_code == 200


def test_the_rules_directly(db):
    sam = create_user(db, "sam@example.com", "Sam")
    for mode, use, demo_ok, create in (("open", True, True, False), ("list", False, False, False),
                                       ("off", False, False, True)):
        assert (may_use_app(db, sam, frozenset(), mode), may_use_demo(db, sam, frozenset(), mode),
                may_create_space(db, sam, frozenset(), mode)) == (use, demo_ok, create), mode
    access.grant(db, "sam@example.com", "demo")
    assert may_use_app(db, sam, frozenset(), "list") and may_use_demo(db, sam, frozenset(), "list")
    assert not may_create_space(db, sam, frozenset(), "list")
    assert not may_use_app(db, sam, frozenset(), "off")
    # The old booleans still work: True is 'open', False is 'off'.
    assert may_use_app(db, sam, frozenset(), True) and not may_use_app(db, sam, frozenset(), False)


def test_deleting_an_account_removes_its_grant(tmp_path):
    e = make(tmp_path, "list")
    access.grant(e.db, "sam@example.com", "full", "beta")
    access.grant(e.db, "pat@example.com", "demo")
    e.sign_in("sam@example.com")
    sam = e.db.execute("SELECT id FROM users WHERE email = 'sam@example.com'").fetchone()["id"]
    purge.delete_account(e.db, e.provider, e.box, sam)
    assert [g["email"] for g in access.grants(e.db)] == ["pat@example.com"]
