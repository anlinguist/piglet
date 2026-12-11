"""Privacy: the policy page, consent before anything is collected, and deleting an account."""

from __future__ import annotations

import anyio
import httpx2

from piglet import conversation as cv
from piglet import privacy, purge
from piglet.scope import Audience
from piglet.server import build_app
from piglet.spaces import create_space, create_user, invite, set_role

from .test_spaces import BASE, api  # noqa: F401  (fixture)


def get(app, path, host="piglet.test"):
    async def go():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE) as c:
            return await c.get(path, headers={"host": host})
    return anyio.run(go)


def test_privacy_page_is_public_and_names_the_contact(api):  # noqa: F811
    from dataclasses import replace
    api.svc.settings = replace(api.svc.settings, privacy_contact="privacy@example.org")
    app = build_app(api.svc)
    r = get(app, "/app/privacy")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'href="mailto:privacy@example.org"' in r.text and privacy.POLICY_VERSION in r.text
    assert "{{" not in r.text and r.headers["content-security-policy"]
    assert get(app, "/app/privacy", host="evil.test").status_code == 400
    # Without a contact it still reads sensibly.
    assert "the person who runs this Piglet" in privacy.page("")
    assert "&lt;b&gt;" in privacy.page("<b>")


def test_terms_page_is_public_and_links_the_policy(api):  # noqa: F811
    app = build_app(api.svc)
    r = get(app, "/app/terms")
    assert r.status_code == 200 and "Terms of Service" in r.text and 'href="/app/privacy"' in r.text
    assert privacy.POLICY_VERSION in r.text and "{{" not in r.text
    assert 'href="/app/terms"' in get(app, "/app/privacy").text


def test_nothing_is_collected_before_consent(api):  # noqa: F811
    api.svc.require_consent = True
    solo = create_user(api.db, "solo@example.com", "Solo")
    assert api.call(solo, "GET", "/app/api/me").json()["privacy"]["accepted"] is False
    r = api.call(solo, "POST", "/app/api/spaces", {"name": "Mine"})
    assert (r.status_code, r.json()["code"]) == (403, "consent_required")
    # Joining by invite and connecting a bank wait for consent too.
    pat = create_user(api.db, "pat@example.com", "Pat")
    inv = invite(api.db, api.sid, api.alex.id, "pat@example.com")
    assert api.call(pat, "POST", f"/app/api/invites/{inv}/accept", {}).json()["code"] == "consent_required"
    assert api.call(api.alex, "POST", api.sp() + "/plaid/link-token", {}).json()["code"] == "consent_required"

    assert api.call(solo, "POST", "/app/api/privacy/consent", {"version": "1999-01-01"}).status_code == 400
    r = api.call(solo, "POST", "/app/api/privacy/consent", {"version": privacy.POLICY_VERSION})
    assert r.json()["accepted"] is True
    assert api.db.execute("SELECT privacy_accepted_at FROM users WHERE id = ?", (solo.id,)).fetchone()[0]
    assert api.call(solo, "POST", "/app/api/spaces", {"name": "Mine"}).status_code == 200
    # A new policy version asks again.
    api.db.execute("UPDATE users SET privacy_version = '2000-01-01' WHERE id = ?", (solo.id,))
    assert api.call(solo, "GET", "/app/api/me").json()["privacy"]["accepted"] is False


def test_deleting_an_account(api):  # noqa: F811
    db, a, s = api.db, api.alex, api.sam
    own = create_space(db, "Sam's own", s)                      # Sam is alone here: deleted
    shared = cv.create_thread(db, api.sid, s.id, shared=True)    # Home: Sam leaves
    kept = cv.add_message(db, shared, author_kind="user", author_user_id=s.id, text="see you at 6")
    cv.remember(db, Audience(api.sid, s.id), "Saving for a surprise")
    invite(db, api.sid, a.id, "later@example.com")
    s_tok = [t for t, item in api.provider.items.items() if item.institution_name == "Card Co"][0]

    plan = {p["name"]: p["action"] for p in api.call(s, "GET", "/app/api/account/deletion").json()["spaces"]}
    assert plan == {"Home": "leave", "Sam's own": "delete"}
    # Alex is Home's only owner and Sam is still in it: Alex has to hand it over or delete it first.
    plan = api.call(a, "GET", "/app/api/account/deletion").json()["spaces"]
    assert [(p["name"], p["action"]) for p in plan] == [("Home", "blocked")]
    assert api.call(a, "DELETE", "/app/api/account", {}).status_code == 403

    assert api.call(s, "DELETE", "/app/api/account", {}).status_code == 200
    assert s_tok in api.provider.removed
    assert db.execute("SELECT count(*) FROM spaces WHERE id = ?", (own,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM memberships WHERE user_id = ?", (s.id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM connections WHERE owner_user_id = ?", (s.id,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM memories WHERE audience_user_id = ?", (s.id,)).fetchone()[0] == 0
    for table in ("web_sessions", "passkeys", "push_subscriptions", "user_profiles", "read_cursors"):
        assert db.execute(f"SELECT count(*) FROM {table} WHERE user_id = ?", (s.id,)).fetchone()[0] == 0, table
    # Nothing identifies Sam any more, anywhere.
    user = db.execute("SELECT * FROM users WHERE id = ?", (s.id,)).fetchone()
    assert (user["display_name"], user["google_sub"]) == (purge.FORMER_MEMBER, None) and user["deleted_at"]
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for col in [c[1] for c in db.execute(f"PRAGMA table_info({table})")]:
            n = db.execute(f"SELECT count(*) FROM {table} WHERE CAST({col} AS TEXT) LIKE '%sam@example.com%'").fetchone()[0]
            assert n == 0, f"{table}.{col}"
    # Shared messages stay with the space, from a former member.
    assert db.execute("SELECT text FROM messages WHERE id = ?", (kept["id"],)).fetchone()[0] == "see you at 6"
    assert [m["display_name"] for m in api.call(a, "GET", api.sp()).json()["members"]] == ["Alex"]
    assert api.call(s, "GET", "/app/api/me").status_code == 401

    # Once Home has another owner, Alex can delete theirs too.
    pat = create_user(db, "pat@example.com", "Pat")
    db.execute("INSERT INTO memberships (space_id, user_id, role, joined_at) VALUES (?, ?, 'member', 0)",
               (api.sid, pat.id))
    set_role(db, api.sid, a.id, pat.id, "owner")
    assert api.call(a, "DELETE", "/app/api/account", {}).status_code == 200
    assert [m["display_name"] for m in api.call(pat, "GET", api.sp()).json()["members"]] == ["Pat"]


def test_retention_sweep_deletes_old_operational_records(api):  # noqa: F811
    from piglet import retention
    db, now = api.db, 2_000_000_000
    old, recent = now - 91 * 86400, now - 10 * 86400
    conn = db.execute("SELECT id FROM connections LIMIT 1").fetchone()[0]
    for t in (old, recent):
        db.execute("INSERT INTO webhook_events (received_at, webhook_type, webhook_code, action) "
                   "VALUES (?, 'ITEM', 'X', 'ignored')", (t,))
        db.execute("INSERT INTO sync_runs (id, connection_id, reason, started_at) VALUES (?, ?, 'poll', ?)",
                   (f"sync_{t}", conn, t))
    db.execute("INSERT INTO usage_daily (user_id, day, tokens) VALUES (?, '2000-01-01', 5)", (api.alex.id,))
    db.execute("INSERT INTO web_sessions (token_hash, user_id, created_at, last_seen, expires_at) "
               "VALUES ('h', ?, 0, 0, ?)", (api.alex.id, now - 1))
    db.execute("INSERT INTO invites (id, space_id, email, invited_by, created_at, expires_at) "
               "VALUES ('inv_x', ?, 'gone@example.com', ?, 0, ?)", (api.sid, api.alex.id, old))
    counts = retention.sweep(db, now)
    assert counts["webhook_events"] == 1 and counts["usage_daily"] == 1 and counts["web_sessions"] == 1
    assert counts["invites"] == 1 and counts["sync_runs"] >= 1
    assert db.execute("SELECT count(*) FROM webhook_events").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM sync_runs WHERE started_at = ?", (recent,)).fetchone()[0] == 1
    # Accepted invites (members' history) stay.
    assert db.execute("SELECT count(*) FROM invites WHERE accepted_at IS NOT NULL").fetchone()[0] >= 1
    assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_an_invite_audit_names_the_invite_not_the_address(api, tmp_path):  # noqa: F811
    """The address lives only on the invite row, which the retention sweep deletes, so someone
    who never joined isn't kept in audit_events. Older events lose it in migration 0015."""
    from piglet.db import _migrations, connect, migrate
    iid = invite(api.db, api.sid, api.alex.id, "Stranger@Example.com")
    detail = api.db.execute("SELECT detail_json FROM audit_events WHERE event = 'invite_created' "
                            "ORDER BY id DESC").fetchone()[0]
    assert iid in detail and "stranger" not in detail.lower()

    db = connect(tmp_path / "old.sqlite3")
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at INTEGER NOT NULL) STRICT")
    for version, name, sql in _migrations():
        if version < 15:
            db.executescript("BEGIN;\n" + sql + f"\nINSERT INTO schema_migrations VALUES ({version}, '{name}', 0);\nCOMMIT;")
    db.execute("INSERT INTO spaces (id, name, created_at) VALUES ('sp_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'S', 0)")
    db.execute("INSERT INTO audit_events (id, space_id, actor, event, detail_json, created_at) VALUES "
               "('aud_1', 'sp_01M4SR6ZWF3JBX1FANKB5NWJ5J', 'usr_x', 'invite_created', '{\"email\": \"s@example.com\"}', 0)")
    migrate(db)
    assert db.execute("SELECT detail_json FROM audit_events WHERE id = 'aud_1'").fetchone()[0] == "{}"


def test_the_policy_names_every_push_service_notifications_can_go_through():
    from piglet import webpush
    owners = {"apple": "Apple", "windows": "Microsoft", "google": "Google", "mozilla": "Mozilla"}
    page = privacy.page("")
    for host in (*webpush.PUSH_HOSTS, *webpush.PUSH_HOST_SUFFIXES):
        [name] = [name for key, name in owners.items() if key in host]  # a new push service: name it in the policy
        assert name in page, host


# --------------------------------------- what a disconnected bank leaves behind --

def _copies_of_sams_card(home, *, shared: bool):
    """Alerts, cards and lookups made from Sam's card, next to ones from the joint account.
    Returns the thread they're in."""
    import json
    from piglet.db import transaction
    from piglet.ids import new_id
    from piglet.proactive import large_charge_alerts, reconnect_alerts, recurring_alerts
    from piglet.spaces import set_account_visibility
    from .conftest import txn
    from .test_proactive import AT, age_connections, conn_for, sync_more
    w, db = home, home.db
    if shared:
        set_account_visibility(db, w.account_id("s-card"), w.sam.id, "shared")
    age_connections(db)
    sync_more(w, "s-card", txn("s-card", -80_000, merchant="Jeweler", date="2026-10-11"),
              *(txn("s-card", -1_799, merchant="Hulu", date=d) for d in ("2026-08-09", "2026-09-09", "2026-10-09")))
    sync_more(w, "joint", txn("joint", -60_000, merchant="Sofa World", date="2026-10-12"))
    assert len(large_charge_alerts(db, AT)) == 2 and len(recurring_alerts(db, AT)) == 1
    with transaction(db):
        db.execute("UPDATE connections SET status = 'reauth_required' WHERE id = ?", (conn_for(w, "s-card"),))
    assert len(reconnect_alerts(db, AT)) == 1

    t = {r["merchant_name"]: r for r in db.execute("SELECT * FROM transactions")}
    hulu = db.execute("SELECT id FROM recurring_series WHERE merchant_name = 'Hulu'").fetchone()["id"]
    row = lambda m, a: {"id": t[m]["id"], "date": t[m]["date"], "pending": False,  # noqa: E731
                        "amountMinor": t[m]["amount_minor"], "currency": "USD", "merchant": m, "category": "Shopping",
                        "account": a}
    table = {"type": "transactions", "title": "Shopping on s-card ••card · October 2026",
             "rows": [row("Jeweler", "s-card ••card"), row("Sofa World", "joint ••oint")], "more": False}
    spending = lambda by, *rows: {"type": "spending", "groupBy": by, "title": "Spending",  # noqa: E731
                                  "rows": [{"label": lb, "spentMinor": n, "currency": "USD", "transactions": 1}
                                           for lb, n in rows]}
    subs = {"type": "recurring", "currency": "USD", "title": "Subscriptions and bills", "monthlyMinor": 1_799 + 1_549,
            "rows": [{"id": hulu, "merchant": "Hulu", "cadence": "monthly", "amountMinor": 1_799, "previousMinor": None,
                      "variable": False, "currency": "USD", "next": "2026-11-09", "stale": False, "paidBack": False,
                      "account": "s-card ••card"},
                     {"id": new_id("rec"), "merchant": "Netflix", "cadence": "monthly", "amountMinor": 1_549,
                      "previousMinor": None, "variable": False, "currency": "USD", "next": "2026-11-09",
                      "stale": False, "paidBack": False, "account": "joint ••oint"}]}
    summary = "Leave $800.00 at Jeweler on 2026-10-11 out of piggy banks"
    pid = new_id("prop")
    alert = next(e for e in db.execute("SELECT * FROM log_entries WHERE label = 'large_txn'")
                 if "Jeweler" in e["text"])
    thread = cv.create_thread(db, w.sid, w.alex.id if shared else w.sam.id, shared=shared,
                              seed_log_entry_id=alert["id"])
    parts = [{"type": "display", "toolCallId": "a", "card": table},
             {"type": "display", "toolCallId": "b", "card": spending("merchant", ("Jeweler", 80_000), ("Sofa World", 60_000))},
             {"type": "display", "toolCallId": "c", "card": spending("category", ("Shopping", 140_000))},
             {"type": "display", "toolCallId": "d", "card": spending("member", ("Sam", 80_000), ("Alex", 60_000))},
             {"type": "display", "toolCallId": "e", "card": subs},
             {"type": "tool_call", "toolCallId": "f", "toolName": "get_transactions", "params": {},
              "result": {"transactions": [{"id": t["Jeweler"]["id"], "merchant": "Jeweler"}]}},
             {"type": "tool_call", "toolCallId": "g", "toolName": "get_spending", "params": {},
              "result": {"_truncated": True, "preview": '{"rows":[{"label":"Jeweler","spent":"$800.00"},{"lab'}},
             {"type": "tool_call", "toolCallId": "h", "toolName": "get_spending", "params": {},
              "result": {"rows": [{"label": "Groceries", "spent": "$60.00"}]}},
             {"type": "proposal", "proposalId": pid, "summary": summary, "status": "accepted"}]
    msg = cv.add_message(db, thread, author_kind="piglet", text="Here you go.", parts=parts)
    aud = Audience(w.sid) if shared else Audience(w.sid, w.sam.id)
    with transaction(db):
        db.execute("INSERT INTO proposals (id, space_id, thread_id, message_id, kind, payload_json, summary, status, "
                   "created_at) VALUES (?, ?, ?, ?, 'exclude', ?, ?, 'accepted', 0)",
                   (pid, w.sid, thread["id"], msg["id"], json.dumps({"transaction_ids": [t["Jeweler"]["id"]],
                                                                      "exclude": True}), summary))
        cv.add_log_entry(db, aud, kind="summary", author_kind="piglet", label="weekly", text="Your week.",
                         parts=[{"type": "display", "toolCallId": "w", "card": dict(table, rows=list(table["rows"]))}])
    return thread


def _assert_only_the_joint_account_is_left(home, thread_id):
    import json
    db = home.db
    dump = json.dumps([[tuple(r) for r in db.execute(f"SELECT * FROM {t}")]
                       for t in ("log_entries", "messages", "proposals", "alerts_sent", "threads")],
                      default=str, ensure_ascii=False)
    for gone in ("Jeweler", "Hulu", "s-card", "••card", "$800", "Card Co"):
        assert gone not in dump
    assert "Sofa World" in dump
    assert [e["label"] for e in db.execute("SELECT label FROM log_entries WHERE kind = 'alert'")] == ["large_txn"]
    parts = json.loads(db.execute("SELECT parts_json FROM messages WHERE thread_id = ?", (thread_id,)).fetchone()[0])
    cards = [p["card"] for p in parts if p["type"] == "display"]
    assert [[r.get("merchant") or r["label"] for r in c["rows"]] for c in cards] == [
        ["Sofa World"], ["Sofa World"], ["Shopping"], ["Alex"], ["Netflix"]]
    assert cards[0]["title"] == "Shopping · October 2026" and cards[4]["monthlyMinor"] == 1_549
    assert cards[2]["rows"][0]["spentMinor"] == 140_000  # a category total stays as it was
    results = [p["result"] for p in parts if p["type"] == "tool_call"]
    assert results == [purge.REDACTED_RESULT, purge.REDACTED_RESULT, {"rows": [{"label": "Groceries", "spent": "$60.00"}]}]
    assert [p["summary"] for p in parts if p["type"] == "proposal"] == [
        "Leave a purchase from a disconnected bank out of piggy banks"]
    weekly = json.loads(db.execute("SELECT parts_json FROM log_entries WHERE label = 'weekly'").fetchone()[0])
    assert [r["merchant"] for r in weekly[0]["card"]["rows"]] == ["Sofa World"]
    keys = [r[0] for r in db.execute("SELECT key FROM alerts_sent")]
    assert keys and all(k.startswith(f"large:{home.account_id('joint')}:") for k in keys)


def test_disconnecting_a_bank_removes_what_alerts_and_cards_copied_from_it(home):
    from piglet.sync import disconnect
    from .test_proactive import conn_for
    thread = _copies_of_sams_card(home, shared=False)
    disconnect(home.db, home.provider, home.box, conn_for(home, "s-card"), home.sam.id)
    _assert_only_the_joint_account_is_left(home, thread["id"])
    row = home.db.execute("SELECT seed_log_entry_id FROM threads WHERE id = ?", (thread["id"],)).fetchone()
    assert row[0] is None  # the thread opened from the deleted alert stays, without it


def test_leaving_removes_shared_copies_of_the_banks_you_take_with_you(home):
    thread = _copies_of_sams_card(home, shared=True)
    purge.remove_member(home.db, home.provider, home.box, home.sid, home.sam.id, home.sam.id)
    _assert_only_the_joint_account_is_left(home, thread["id"])


def test_deleting_an_account_redacts_where_it_leaves_and_not_where_it_deletes(home, monkeypatch):
    """Sam's account goes: Home stays (Alex is in it), so copies of Sam's banks there are redacted.
    Deleting a whole space skips that, since everything in it goes anyway."""
    from .test_proactive import conn_for
    redacted = []
    real = purge._redact_copies
    monkeypatch.setattr(purge, "_redact_copies", lambda db, gone: redacted.append(set(gone.ids)) or real(db, gone))
    sams = conn_for(home, "s-card")
    purge.delete_account(home.db, home.provider, home.box, home.sam.id)
    assert len(redacted) == 1 and sams in redacted[0]
    redacted.clear()
    purge.delete_space(home.db, home.provider, home.box, home.sid, home.alex.id)
    assert redacted == []
    assert home.db.execute("SELECT count(*) FROM transactions").fetchone()[0] == 0
    assert home.db.execute("SELECT count(*) FROM log_entries").fetchone()[0] == 0


def test_home_page_is_public_and_links_the_policy_and_terms(api):  # noqa: F811
    """What Google's consent-screen review looks at: public, says what the app is and what it
    does with Google data, and links the policy and terms."""
    from dataclasses import replace
    api.svc.settings = replace(api.svc.settings, privacy_contact="privacy@example.org", demo_mode="open")
    app = build_app(api.svc)
    r = get(app, "/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'href="/app/privacy"' in r.text and 'href="/app/terms"' in r.text and 'href="/app/"' in r.text
    assert "name, email address and profile" in r.text and "never moves money" in r.text
    assert "Try the demo" in r.text and 'href="mailto:privacy@example.org"' in r.text
    assert "{{" not in r.text and r.headers["content-security-policy"]
    assert get(app, "/", host="evil.test").status_code == 400
    api.svc.settings = replace(api.svc.settings, demo_mode="list")
    assert "by invitation" in get(build_app(api.svc), "/").text
