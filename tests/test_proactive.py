"""Proactive v1: alerts follow the audience of the data, fire at most once, and the weekly
summary is a read-only log turn."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import anyio
import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from piglet import proactive, webpush
from piglet.agent import Agent
from piglet.categories import ids_by_key
from piglet.chat import Hub
from piglet.db import transaction
from piglet.providers.base import SyncBatch
from piglet.proactive import Proactive, budget_alerts, large_charge_alerts, reconnect_alerts, recurring_alerts, scan

from .conftest import FakeBackend, block_text, block_tool, make_piggy_bank, txn

AT = 1_791_900_000  # 2026-10-13
SUNDAY_EVENING = datetime(2026, 10, 18, 18, 30, tzinfo=ZoneInfo("America/Denver")).timestamp()


def entries(db, label=None):
    rows = db.execute("SELECT * FROM log_entries WHERE kind IN ('alert', 'summary') ORDER BY id").fetchall()
    return [r for r in rows if label is None or r["label"] == label]


def conn_for(home, provider_account_id):
    return home.db.execute("SELECT connection_id FROM accounts WHERE provider_account_id = ?",
                           (provider_account_id,)).fetchone()[0]


def age_connections(db):
    """Pretend the banks were linked a while ago, so new transactions aren't the history import."""
    with transaction(db):
        db.execute("UPDATE connections SET created_at = created_at - 7200")
        db.execute("UPDATE transactions SET created_at = created_at - 7200")


def sync_more(home, provider_account_id, *txns):
    cid = conn_for(home, provider_account_id)
    item_id = home.db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    token = next(tok for tok, item in home.provider.items.items() if item.item_id == item_id)
    return home.sync(cid, token, SyncBatch(added=list(txns)))


# --------------------------------------------------------- recurring charges --

def test_recurring_alerts_new_series_and_price_increases_not_history(home):
    netflix = lambda a, d: txn("joint", -a, merchant="Netflix", date=d, primary="ENTERTAINMENT")  # noqa: E731
    # Imported with the bank: Netflix is already recurring, Hulu has two charges so far.
    sync_more(home, "joint", netflix(1_549, "2026-07-09"), netflix(1_549, "2026-08-09"), netflix(1_549, "2026-09-09"),
              txn("joint", -999, merchant="Hulu", date="2026-08-05"), txn("joint", -999, merchant="Hulu", date="2026-09-05"))
    sync_more(home, "a-card", txn("a-card", -1_099, merchant="Spotify", date="2026-08-03", id="s1"),
              txn("a-card", -1_099, merchant="Spotify", date="2026-09-03", id="s2"))
    assert recurring_alerts(home.db, AT) == []

    age_connections(home.db)
    sync_more(home, "joint", netflix(1_799, "2026-10-09"), txn("joint", -999, merchant="Hulu", date="2026-10-05"))
    sync_more(home, "a-card", txn("a-card", -1_099, merchant="Spotify", date="2026-10-03", id="s3"))
    out = recurring_alerts(home.db, AT)
    assert sorted(e.title for e in out) == ["New recurring charge", "New recurring charge", "Price went up"]
    by_text = {e["text"].split("**")[1]: e for e in entries(home.db, "recurring_change")}
    assert by_text["Netflix"]["text"] == "**Netflix** went up from $15.49 to $17.99."
    assert by_text["Hulu"]["text"].startswith("**Hulu** looks like a new monthly charge, $9.99 on joint ••oint. Next one around")
    assert "Nov 5" in by_text["Hulu"]["text"] and by_text["Hulu"]["audience"] == "shared"
    # Alex's private card: only Alex hears about it.
    assert (by_text["Spotify"]["audience"], by_text["Spotify"]["audience_user_id"]) == ("private", home.alex.id)
    assert recurring_alerts(home.db, AT) == []


def test_no_price_alert_for_a_series_someone_dismissed_or_work_pays_back(home):
    from piglet import recurring
    gas = lambda a, d, m="Costco Gas": txn("joint", -a, merchant=m, date=d, primary="TRANSPORTATION")  # noqa: E731
    sync_more(home, "joint", *(gas(4_000, d) for d in ("2026-07-02", "2026-08-02", "2026-09-02")),
              *(gas(2_000, d, "Phone Plan") for d in ("2026-07-04", "2026-08-04", "2026-09-04")))
    ids = {r["merchant_name"]: r["id"] for r in home.db.execute("SELECT id, merchant_name FROM recurring_series")}
    recurring.set_choice(home.db, ids["Costco Gas"], "not_recurring")
    recurring.set_choice(home.db, ids["Phone Plan"], "paid_back")
    age_connections(home.db)
    sync_more(home, "joint", gas(4_500, "2026-10-02"), gas(2_500, "2026-10-04", "Phone Plan"))
    assert home.db.execute("SELECT count(*) FROM recurring_series WHERE previous_amount_minor < last_amount_minor "
                           "AND status = 'active'").fetchone()[0] == 2  # the increases are there
    assert recurring_alerts(home.db, AT) == [] and entries(home.db, "recurring_change") == []


# ------------------------------------------------------------- large charges --

def test_large_charges_follow_account_visibility_and_fire_once(home):
    # The history import (linked moments ago) never alerts, however large.
    sync_more(home, "joint", txn("joint", -90_000, merchant="Old Furniture", date="2026-10-12"))
    assert large_charge_alerts(home.db, AT) == []

    age_connections(home.db)
    sync_more(home, "joint",
              txn("joint", -60_000, merchant="Sofa World", date="2026-10-12"),
              txn("joint", -100, merchant="Coffee", date="2026-10-12"),
              txn("joint", -90_000, merchant="Rent", date="2026-10-01"),  # too old
              txn("joint", -90_000, merchant="To savings", date="2026-10-12", primary="TRANSFER_OUT"),
              txn("joint", 90_000, merchant="Payroll", date="2026-10-12", primary="INCOME"))
    sync_more(home, "a-card", txn("a-card", -80_000, merchant="Golf Club", date="2026-10-11"))
    out = large_charge_alerts(home.db, AT)
    assert [e.title for e in out] == ["Large charge", "Large charge"]
    shared, private = entries(home.db, "large_txn")
    assert shared["audience"] == "shared" and "**$600** at **Sofa World**" in shared["text"]
    assert private["audience"] == "private" and private["audience_user_id"] == home.alex.id
    assert "Golf Club" in private["text"]
    assert large_charge_alerts(home.db, AT) == []

    # A pending charge alerts once; its posted version doesn't alert again.
    sync_more(home, "joint", txn("joint", -70_000, id="p1", merchant="Airline", date="2026-10-12", pending=True))
    assert len(large_charge_alerts(home.db, AT)) == 1
    sync_more(home, "joint", txn("joint", -70_000, id="p1-posted", pending_id="p1", merchant="Airline",
                                 date="2026-10-13"))
    assert large_charge_alerts(home.db, AT) == []


def test_large_charge_threshold_and_off(home):
    from piglet.spaces import AccessError, set_large_txn_threshold
    age_connections(home.db)
    with pytest.raises(AccessError):
        set_large_txn_threshold(home.db, home.sid, home.sam.id, 0)
    with pytest.raises(ValueError):
        set_large_txn_threshold(home.db, home.sid, home.alex.id, 12_345)
    set_large_txn_threshold(home.db, home.sid, home.alex.id, 0)
    sync_more(home, "joint", txn("joint", -900_000, merchant="Car", date="2026-10-12"))
    assert large_charge_alerts(home.db, AT) == []
    set_large_txn_threshold(home.db, home.sid, home.alex.id, 1000_00)
    assert len(large_charge_alerts(home.db, AT)) == 1


# --------------------------------------------------------------- piggy banks --

def test_piggy_bank_alerts_at_80_then_100(home):
    cats = ids_by_key(home.db, home.sid)
    # Set up last month: this isn't the space's first month (that's below).
    make_piggy_bank(home.db, home.sid, home.alex.id, "Eating out", 10_000, "2026-09", category_ids=[cats["dining"]])
    assert budget_alerts(home.db, AT) == []
    sync_more(home, "joint", txn("joint", -8_500, merchant="Bistro", primary="FOOD_AND_DRINK", date="2026-10-10"))
    # Private card spending never counts toward piggy banks.
    sync_more(home, "a-card", txn("a-card", -5_000, merchant="Bar", primary="FOOD_AND_DRINK", date="2026-10-10"))
    out = budget_alerts(home.db, AT)
    assert [e.title for e in out] == ["Piggy bank low"]
    first = entries(home.db, "budget_threshold")[0]
    assert first["audience"] == "shared"
    assert first["text"] == "**Eating out** is down to $15 for the next 18 days."
    assert budget_alerts(home.db, AT) == []
    sync_more(home, "joint", txn("joint", -2_000, merchant="Diner", primary="FOOD_AND_DRINK", date="2026-10-11"))
    assert [e.title for e in budget_alerts(home.db, AT)] == ["Over budget"]
    assert entries(home.db, "budget_threshold")[1]["text"] == \
        "You're $5 over on **Eating out** this month."
    assert budget_alerts(home.db, AT) == []


def test_the_first_month_goes_easy(home):
    """A space's first budget month began partway through: no "running low" nudge, and going over
    says it won't line up yet and what Piglet can do."""
    cats = ids_by_key(home.db, home.sid)
    make_piggy_bank(home.db, home.sid, home.alex.id, "Eating out", 10_000, category_ids=[cats["dining"]])
    sync_more(home, "joint", txn("joint", -8_500, merchant="Bistro", primary="FOOD_AND_DRINK", date="2026-10-10"))
    assert budget_alerts(home.db, AT) == []
    sync_more(home, "joint", txn("joint", -2_000, merchant="Diner", primary="FOOD_AND_DRINK", date="2026-10-11"))
    assert [e.title for e in budget_alerts(home.db, AT)] == ["Over budget"]
    assert entries(home.db, "budget_threshold")[0]["text"] == (
        "You're $5 over on **Eating out** this month. It's your first month, so it won't line up yet. "
        "Piglet can move money from another piggy bank to cover it.")


# ----------------------------------------------------------------- reconnect --

def test_reconnect_nudge_is_private_and_rearms(home):
    cid = conn_for(home, "s-card")
    def set_status(s):
        with transaction(home.db):
            home.db.execute("UPDATE connections SET status = ? WHERE id = ?", (s, cid))
    set_status("reauth_required")
    out = reconnect_alerts(home.db, AT)
    assert [e.title for e in out] == ["Reconnect Card Co"]
    e = entries(home.db, "reconnect")[0]
    assert e["audience"] == "private" and e["audience_user_id"] == home.sam.id
    assert reconnect_alerts(home.db, AT) == []
    set_status("ok")
    assert reconnect_alerts(home.db, AT) == []
    set_status("reauth_required")
    assert len(reconnect_alerts(home.db, AT)) == 1


# ------------------------------------------------------------ weekly + runner --

class FakePush:
    def __init__(self):
        self.sent = []

    def send(self, db, user_id, title, body, url="/app/"):
        self.sent.append((user_id, title, body, url))
        return []


def test_weekly_summary_is_a_read_only_log_turn_delivered_to_everyone(home):
    backend = FakeBackend(
        [block_tool("remember", {"text": "sneaky"}), block_tool("spending", {"date_from": "2026-10-12",
                                                                             "date_to": "2026-10-18",
                                                                             "group_by": "category"}),
         block_tool("show_spending", {"date_from": "2026-10-12", "date_to": "2026-10-18", "group_by": "category"})],
        [block_text("**$150 spent this week.**\n- Groceries $60")])
    hub, push = Hub(), FakePush()
    _, q_alex = hub.subscribe(home.sid, home.alex.id)
    p = Proactive(home.path, hub, push=push, agent=Agent(home.path, backend, clock=lambda: SUNDAY_EVENING),
                  clock=lambda: SUNDAY_EVENING)
    anyio.run(p.tick)

    tools = {t["name"] for t in backend.calls[0]["tools"]}
    assert "spending" in tools and "remember" not in tools and not any(n.startswith("propose_") for n in tools)
    assert "show_spending" in tools
    assert "a log entry for everyone in the space" in backend.calls[0]["messages"][-1]["content"]
    assert home.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0  # the remember call was refused
    weekly = entries(home.db, "weekly")
    assert len(weekly) == 1 and weekly[0]["audience"] == "shared" and weekly[0]["kind"] == "summary"
    # The chart it showed is kept on the entry, under its text.
    parts = json.loads(weekly[0]["parts_json"])
    assert [p["type"] for p in parts] == ["display"] and parts[0]["card"]["type"] == "spending"
    assert q_alex.get_nowait()["entry"]["label"] == "weekly"
    assert sorted(u for u, *_ in push.sent) == sorted([home.alex.id, home.sam.id])
    assert push.sent[0][1] == "Weekly summary" and push.sent[0][2] == "$150 spent this week. - Groceries $60"
    assert push.sent[0][3] == f"/app/?space={home.sid}&view=log"

    anyio.run(p.tick)  # once per week
    assert len(entries(home.db, "weekly")) == 1
    # Outside the window: nothing due.
    assert proactive.weekly_due(home.db, AT) == []


def test_weekly_failure_is_retried(home):
    backend = FakeBackend(RuntimeError("down"), [block_text("**Quiet week.**")])
    p = Proactive(home.path, Hub(), agent=Agent(home.path, backend, clock=lambda: SUNDAY_EVENING),
                  clock=lambda: SUNDAY_EVENING)
    anyio.run(p.tick)
    assert entries(home.db, "weekly") == []
    anyio.run(p.tick)
    assert [e["text"] for e in entries(home.db, "weekly")] == ["**Quiet week.**"]


def test_private_alerts_push_only_to_their_owner(home):
    cid = conn_for(home, "a-card")
    with transaction(home.db):
        home.db.execute("UPDATE connections SET status = 'reauth_required' WHERE id = ?", (cid,))
    hub, push = Hub(), FakePush()
    _, q_sam = hub.subscribe(home.sid, home.sam.id)
    _, q_alex = hub.subscribe(home.sid, home.alex.id)
    p = Proactive(home.path, hub, push=push, clock=lambda: AT)
    anyio.run(p.tick)
    assert [u for u, *_ in push.sent] == [home.alex.id]
    assert q_sam.empty() and q_alex.get_nowait()["type"] == "log"


def test_scan_keeps_going_when_a_job_fails(home, monkeypatch):
    def boom(db, at):
        raise RuntimeError("x")
    monkeypatch.setattr(proactive, "budget_alerts", boom)
    cid = conn_for(home, "joint")
    with transaction(home.db):
        home.db.execute("UPDATE connections SET status = 'reauth_required' WHERE id = ?", (cid,))
    assert len(scan(home.db, AT)) == 1


# ------------------------------------------------------------------ web push --

def _sub(host="web.push.apple.com", n=1):
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": f"https://{host}/sub/{n}", "keys": {"p256dh": webpush._b64e(pub),
                                                           "auth": webpush._b64e(b"0123456789abcdef")}}


def test_subscriptions_are_validated_capped_and_owned_by_one_user(world):
    assert webpush.parse_subscription(_sub("evil.test")) is None
    assert webpush.parse_subscription({**_sub(), "keys": {"p256dh": "x", "auth": "y"}}) is None
    for n in range(7):
        webpush.subscribe(world.db, world.alex.id, webpush.parse_subscription(_sub(n=n)))
    assert webpush.count(world.db, world.alex.id) == webpush.MAX_SUBSCRIPTIONS
    # A shared phone: the same endpoint under another account moves to that account.
    webpush.subscribe(world.db, world.sam.id, webpush.parse_subscription(_sub(n=6)))
    assert webpush.count(world.db, world.alex.id) == webpush.MAX_SUBSCRIPTIONS - 1
    assert webpush.count(world.db, world.sam.id) == 1


def test_send_encrypts_and_drops_gone_subscriptions(world):
    seen = []

    def service(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(410 if request.url.path.endswith("/2") else 201)
    wp = webpush.WebPush(webpush.generate_vapid_key(), "mailto:ops@example.com",
                         http=httpx2.Client(transport=httpx2.MockTransport(service)))
    for n in (1, 2):
        webpush.subscribe(world.db, world.alex.id, webpush.parse_subscription(_sub(n=n)))
    results = wp.send(world.db, world.alex.id, "Piglet", "Hello")
    assert sorted(r.status for r in results) == [201, 410]
    assert webpush.count(world.db, world.alex.id) == 1
    assert all(r.headers["content-encoding"] == "aes128gcm" and b"Hello" not in r.content for r in seen)
    assert seen[0].headers["authorization"].startswith("vapid ")


def test_a_fake_purchase_goes_through_sync_and_sets_off_alerts(home):
    from piglet.sync import add_fake_purchase
    age_connections(home.db)
    joint = home.account_id("joint")
    tid = add_fake_purchase(home.db, joint, amount_minor=65_000, merchant="Big Dinner", primary="FOOD_AND_DRINK",
                            txn_date="2026-10-12")
    row = home.db.execute("SELECT t.amount_minor, c.key FROM transactions t JOIN categories c "
                          "ON c.id = t.category_id WHERE t.id = ?", (tid,)).fetchone()
    assert (row["amount_minor"], row["key"]) == (-65_000, "dining")
    assert [e.title for e in large_charge_alerts(home.db, AT)] == ["Large charge"]


# ------------------------------------------------------------ sorting purchases --

def test_purchases_in_a_shared_category_ask_the_space_once_with_one_push(home):
    from piglet.proactive import sort_questions
    cats = ids_by_key(home.db, home.sid)
    family = make_piggy_bank(home.db, home.sid, home.alex.id, "Family fun", 50_000, category_ids=[cats["shopping"]])
    alex = make_piggy_bank(home.db, home.sid, home.alex.id, "Alex fun", 20_000, category_ids=[cats["shopping"]])
    shop = lambda amount, merchant, **kw: txn("joint", -amount, merchant=merchant, primary="GENERAL_MERCHANDISE",  # noqa: E731
                                              date="2026-10-12", **kw)
    sync_more(home, "joint", shop(9_000, "Old Store"))  # the history import: never asked about
    assert sort_questions(home.db, AT) == []

    age_connections(home.db)
    sync_more(home, "joint", shop(4_500, "Amazon", id="a1", pending=True), shop(2_000, "Target"),
              txn("joint", -700, merchant="Bistro", primary="FOOD_AND_DRINK", date="2026-10-12"))  # one piggy bank
    out = sort_questions(home.db, AT)
    assert [(e.title, e.push) for e in out] == [("2 purchases to sort", True), ("Which piggy bank?", False)]
    assert out[0].push_text == "$45 at Amazon; $20 at Target"
    entry = home.db.execute("SELECT text, payload_json FROM log_entries WHERE id = ?", (out[0].entry_id,)).fetchone()
    assert entry["text"] == "Which piggy bank was **$45 at Amazon**?"
    assert [o["name"] for o in json.loads(entry["payload_json"])["sort"]["options"]] == ["Family fun", "Alex fun"]
    assert sort_questions(home.db, AT) == []  # asked once

    # Sorted the first Amazon purchase; the next one is asked with Alex fun first, and the posted
    # version of an asked-about pending purchase isn't asked about again.
    from piglet import piggy_banks
    from piglet.scope import Audience, scope_for
    a1 = home.db.execute("SELECT id FROM transactions WHERE provider_txn_id = 'a1'").fetchone()[0]
    piggy_banks.sort(home.db, scope_for(home.db, Audience(home.sid)), home.sam.id, a1, alex)
    sync_more(home, "joint", shop(4_500, "Amazon", id="a1-posted", pending_id="a1"), shop(3_000, "Amazon", id="a2"))
    [e] = sort_questions(home.db, AT)
    sort = json.loads(home.db.execute("SELECT payload_json FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone()[0])["sort"]
    assert ([o["id"] for o in sort["options"]], sort["suggested"]) == ([alex, family], alex)



def test_a_canceled_purchase_closes_its_sort_question(home):
    from piglet.proactive import canceled_sorts, sort_questions
    from piglet.providers.base import RemovedTxn
    cats = ids_by_key(home.db, home.sid)
    make_piggy_bank(home.db, home.sid, home.alex.id, "Family fun", 50_000, category_ids=[cats["shopping"]])
    make_piggy_bank(home.db, home.sid, home.alex.id, "Alex fun", 20_000, category_ids=[cats["shopping"]])
    age_connections(home.db)
    hold = txn("joint", -9_000, merchant="Hotel", primary="GENERAL_MERCHANDISE", date="2026-10-12", id="hold", pending=True)
    sync_more(home, "joint", hold)
    [e] = sort_questions(home.db, AT)
    assert canceled_sorts(home.db, AT) == []  # still there
    cid = conn_for(home, "joint")
    item = home.db.execute("SELECT provider_item_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    token = next(tok for tok, it in home.provider.items.items() if it.item_id == item)
    home.sync(cid, token, SyncBatch(removed=[RemovedTxn("hold", "joint")]))
    [closed] = canceled_sorts(home.db, AT)
    assert (closed.entry_id, closed.push) == (e.entry_id, False)
    payload = json.loads(home.db.execute("SELECT payload_json FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone()[0])
    assert payload["sort"]["canceled"] is True
    assert canceled_sorts(home.db, AT) == []  # once


def test_monthly_recap_on_the_3rd_once(home):
    from piglet.proactive import monthly_recaps
    cats = ids_by_key(home.db, home.sid)
    make_piggy_bank(home.db, home.sid, home.alex.id, "Groceries", 50_000, "2026-09", category_ids=[cats["groceries"]],
                    leftover="put_toward", leftover_to="Credit card debt")
    make_piggy_bank(home.db, home.sid, home.alex.id, "Eating out", 10_000, "2026-09", category_ids=[cats["dining"]],
                    leftover="rollover")
    make_piggy_bank(home.db, home.sid, home.alex.id, "Fun", 5_000, "2026-09")
    sync_more(home, "joint", txn("joint", -15_000, merchant="Bistro", primary="FOOD_AND_DRINK", date="2026-09-20"),
              txn("joint", -20_000, merchant="Safeway", primary="FOOD_AND_DRINK", detailed="FOOD_AND_DRINK_GROCERIES",
                  date="2026-09-21"))
    tz = ZoneInfo("America/Denver")
    second = datetime(2026, 10, 2, 12, tzinfo=tz).timestamp()
    third_early = datetime(2026, 10, 3, 7, tzinfo=tz).timestamp()
    third = datetime(2026, 10, 3, 9, 30, tzinfo=tz).timestamp()
    assert monthly_recaps(home.db, second) == [] and monthly_recaps(home.db, third_early) == []
    [e] = monthly_recaps(home.db, third)
    assert e.title == "September recap"
    text = home.db.execute("SELECT text FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone()[0]
    assert text == ("**September is done.** $350 left across your piggy banks. Put $300 toward Credit card debt. "
                    "Over: Eating out by $50.")
    assert monthly_recaps(home.db, third + 3600) == []  # once
