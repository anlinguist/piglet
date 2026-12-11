"""Recurring detection: cadences, fixed vs variable amounts, splits, staleness, visibility."""

from __future__ import annotations

from datetime import date, timedelta

from piglet import queries, recurring
from piglet.providers.base import SyncBatch
from piglet.scope import Audience, scope_for
from piglet.spaces import set_account_visibility

from .conftest import TODAY, acct, txn


def every(days: int, n: int, *, last: date = TODAY - timedelta(days=3)) -> list[str]:
    return [(last - timedelta(days=days * i)).isoformat() for i in reversed(range(n))]


def monthly(n: int, day: int = 9) -> list[str]:
    out, y, m = [], TODAY.year, TODAY.month
    for _ in range(n):
        out.append(date(y, m, day).isoformat())
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(out))


def series(w):
    rows = w.db.execute("SELECT * FROM recurring_series ORDER BY merchant_name, match_key").fetchall()
    return {r["merchant_name"] if "|" not in (r["match_key"] or "") else r["match_key"]: r for r in rows}


def link_with(w, txns, *, user=None, accounts=("chk",)):
    conn, tok = w.link(user or w.alex)
    w.sync(conn, tok, SyncBatch(accounts=[acct(a) for a in accounts], added=txns))
    return conn, tok


def test_detects_subscriptions_and_bills_but_not_shopping(world):
    txns = (
        [txn("chk", -1_549, merchant="Netflix", date=d, primary="ENTERTAINMENT") for d in monthly(6)]
        + [txn("chk", -9_900, merchant="Costco", date=d, primary="GENERAL_MERCHANDISE")
           for d in ("2025-10-01",)]  # a membership renewal a year ago, and again below
        + [txn("chk", -9_900, merchant="Costco", date="2026-10-01", primary="GENERAL_MERCHANDISE")]
        + [txn("chk", -a, merchant="City Power", date=d, primary="RENT_AND_UTILITIES")
           for a, d in zip((8_200, 11_900, 14_300, 9_800), monthly(4, day=2))]
        + [txn("chk", -2_500, merchant="Gym", date=d, primary="PERSONAL_CARE",
               detailed="PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS") for d in every(14, 5)]
        # Weekly groceries with varying totals: not recurring.
        + [txn("chk", -a, merchant="Safeway", date=d, primary="FOOD_AND_DRINK", detailed="FOOD_AND_DRINK_GROCERIES")
           for a, d in zip((6_100, 13_400, 4_200, 9_900, 11_000, 7_700), every(7, 6))]
        # A one-off purchase.
        + [txn("chk", -45_000, merchant="Couch Store", date="2026-09-20", primary="HOME_IMPROVEMENT")]
    )
    link_with(world, txns)
    s = series(world)
    assert set(s) == {"Netflix", "Costco", "City Power", "Gym"}
    assert (s["Netflix"]["cadence"], s["Netflix"]["amount_kind"], s["Netflix"]["expected_amount_minor"]) == ("monthly", "fixed", 1_549)
    assert s["Netflix"]["next_expected_date"] == "2026-11-09" and s["Netflix"]["status"] == "active"
    assert (s["Costco"]["cadence"], s["Costco"]["next_expected_date"]) == ("yearly", "2027-10-01")
    assert (s["City Power"]["amount_kind"], s["City Power"]["last_amount_minor"]) == ("variable", 9_800)
    assert s["Gym"]["cadence"] == "biweekly"
    linked = world.db.execute("SELECT count(*) FROM transactions WHERE recurring_series_id = ?",
                              (s["Netflix"]["id"],)).fetchone()[0]
    assert linked == 6


def test_price_increase_keeps_the_series(world):
    amounts = (1_549, 1_549, 1_549, 1_799)
    link_with(world, [txn("chk", -a, merchant="Netflix", date=d, primary="ENTERTAINMENT")
                      for a, d in zip(amounts, monthly(4))])
    s = series(world)["Netflix"]
    assert (s["expected_amount_minor"], s["previous_amount_minor"], s["last_amount_minor"]) == (1_549, 1_549, 1_799)


def test_two_subscriptions_at_one_merchant_are_split(world):
    txns = ([txn("chk", -99, merchant="Apple", date=d) for d in monthly(4, day=3)]
            + [txn("chk", -999, merchant="Apple", date=d) for d in monthly(4, day=17)]
            + [txn("chk", -129_900, merchant="Apple", date="2026-08-12")])  # a laptop
    link_with(world, txns)
    keys = sorted(r["match_key"] for r in world.db.execute("SELECT match_key FROM recurring_series"))
    assert keys == ["apple|99", "apple|999"]


def test_a_stopped_subscription_goes_stale_and_dismissals_stick(world):
    old = [d for d in monthly(9)[:5]]  # five months, then nothing for four
    conn, tok = link_with(world, [txn("chk", -1_000, merchant="Old App", date=d) for d in old])
    assert series(world)["Old App"]["status"] == "stale"
    # Dismissed by a person: never comes back as active.
    world.db.execute("UPDATE recurring_series SET status = 'cancelled_by_user'")
    world.sync(conn, tok, SyncBatch(accounts=[acct("chk")], added=[
        txn("chk", -1_000, merchant="Old App", date=d) for d in monthly(3, day=20)]))
    assert series(world)["Old App"]["status"] == "cancelled_by_user"


def test_description_only_charges_group_by_normalized_text(world):
    link_with(world, [txn("chk", -4_000, merchant=None, description=f"ACH DEBIT CITY WATER #{n} PPD", date=d,
                          primary="RENT_AND_UTILITIES") for n, d in enumerate(monthly(3))])
    assert list(series(world)) == ["City Water"]
    assert recurring.merchant_key(None, "POS PURCHASE SPOTIFY 12345") == ("spotify", "Spotify")


def test_series_follow_account_visibility(world):
    conn, tok = world.link(world.alex)
    world.sync(conn, tok, SyncBatch(accounts=[acct("joint"), acct("a-card", type="credit")], added=(
        [txn("joint", -1_549, merchant="Netflix", date=d) for d in monthly(3)]
        + [txn("a-card", -1_099, merchant="Spotify", date=d) for d in monthly(3)])))
    set_account_visibility(world.db, world.account_id("a-card"), world.alex.id, "private")
    names = lambda aud: [r["merchant_name"] for r in queries.recurring(world.db, scope_for(world.db, aud))]  # noqa: E731
    assert names(Audience(world.sid)) == ["Netflix"]
    assert names(Audience(world.sid, world.sam.id)) == ["Netflix"]
    assert names(Audience(world.sid, world.alex.id)) == ["Netflix", "Spotify"]


def test_add_period_clamps_month_ends():
    m = recurring.BY_NAME["monthly"]
    assert recurring.add_period(date(2026, 1, 31), m) == date(2026, 2, 28)
    assert recurring.add_period(date(2026, 12, 15), m) == date(2027, 1, 15)
    assert recurring.add_period(date(2028, 2, 29), recurring.BY_NAME["yearly"]) == date(2029, 2, 28)


def test_repeat_orders_at_a_restaurant_are_not_a_subscription(world):
    """Chipotle now and then, with the same order twice a year apart: not a yearly subscription."""
    dining = lambda a, d: txn("chk", -a, merchant="Chipotle", date=d, primary="FOOD_AND_DRINK",  # noqa: E731
                              detailed="FOOD_AND_DRINK_FAST_FOOD")
    conn, tok = link_with(world, [dining(1_240, "2025-10-05"), dining(1_890, "2026-01-14"), dining(2_310, "2026-04-02"),
                                  dining(1_655, "2026-07-21"), dining(1_240, "2026-10-04")])
    assert series(world) == {}
    # One detected before the rules got stricter is dropped on the next sync, not left as "stale".
    acct_id = world.db.execute("SELECT id FROM accounts").fetchone()[0]
    world.db.execute(
        "INSERT INTO recurring_series (id, space_id, account_id, match_key, merchant_name, cadence, amount_kind, "
        "currency, expected_amount_minor, last_amount_minor, last_date, next_expected_date, status, detected_by, "
        "created_at, updated_at) VALUES ('rec_old', ?, ?, 'chipotle|1240', 'Chipotle', 'yearly', 'fixed', 'USD', "
        "1240, 1240, '2026-10-04', '2027-10-04', 'active', 'piglet', 0, 0)", (world.sid, acct_id))
    world.sync(conn, tok, SyncBatch())
    assert series(world) == {}


def test_interest_fees_and_appointments_are_never_subscriptions(world):
    """Card interest, a monthly haircut and a monthly massage repeat like clockwork, but they
    aren't subscriptions."""
    link_with(world, [txn("chk", -4_210 - i, merchant="Interest Charge", date=d, primary="BANK_FEES",
                          detailed="BANK_FEES_INTEREST_CHARGE") for i, d in enumerate(monthly(6))]
              + [txn("chk", -6_500, merchant="Sahair Salon", date=d, primary="PERSONAL_CARE",
                     detailed="PERSONAL_CARE_HAIR_AND_BEAUTY") for d in monthly(5)]
              + [txn("chk", -12_000, merchant="Telluride Massage Company", date=d, primary="PERSONAL_CARE",
                     detailed="PERSONAL_CARE_OTHER_PERSONAL_CARE") for d in monthly(4)])
    assert series(world) == {}


def test_insurance_is_a_bill_not_a_subscription(world):
    link_with(world, [txn("chk", -14_800, merchant="Progressive", date=d, primary="GENERAL_SERVICES",
                          detailed="GENERAL_SERVICES_INSURANCE") for d in monthly(5)]
              + [txn("chk", -1_549, merchant="Netflix", date=d, primary="ENTERTAINMENT") for d in monthly(5)])
    scope = scope_for(world.db, Audience(world.sid))
    assert [r["merchant_name"] for r in queries.recurring(world.db, scope, kind="subscriptions")] == ["Netflix"]
    assert [r["merchant_name"] for r in queries.recurring(world.db, scope, kind="bills")] == ["Progressive"]


def test_an_older_interest_series_is_hidden_before_the_next_sync(world):
    """A series detected before the rules changed stays in the table until its account syncs,
    but never shows."""
    link_with(world, [txn("chk", -1_549, merchant="Netflix", date=d, primary="ENTERTAINMENT") for d in monthly(4)]
              + [txn("chk", -4_200, merchant="Interest Charge", date="2026-10-01", primary="BANK_FEES",
                     detailed="BANK_FEES_INTEREST_CHARGE")])
    acct_id = world.db.execute("SELECT id FROM accounts").fetchone()[0]
    last = world.db.execute("SELECT id FROM transactions WHERE merchant_name = 'Interest Charge'").fetchone()[0]
    world.db.execute(
        "INSERT INTO recurring_series (id, space_id, account_id, match_key, merchant_name, cadence, amount_kind, "
        "currency, expected_amount_minor, last_amount_minor, last_date, last_txn_id, next_expected_date, status, "
        "detected_by, created_at, updated_at) VALUES ('rec_int', ?, ?, 'interest charge', 'Interest Charge', "
        "'monthly', 'fixed', 'USD', 4200, 4200, '2026-10-01', ?, '2026-11-01', 'active', 'piglet', 0, 0)",
        (world.sid, acct_id, last))
    scope = scope_for(world.db, Audience(world.sid))
    assert [r["merchant_name"] for r in queries.recurring(world.db, scope)] == ["Netflix"]


def test_cancelled_not_recurring_and_paid_back(world):
    """What people say sticks through every sync: cancelled leaves the list and a later charge is
    flagged; 'not a subscription' never shows; paid back by work leaves its charges out of piggy
    banks and the monthly total."""
    from piglet.proactive import charged_after_cancel
    conn, tok = link_with(world, [txn("chk", -1_549, merchant="Netflix", date=d, primary="ENTERTAINMENT") for d in monthly(4)]
                          + [txn("chk", -1_500, merchant="Zoom", date=d, primary="GENERAL_SERVICES") for d in monthly(4, day=3)]
                          + [txn("chk", -999, merchant="Costco Gas", date=d, primary="GENERAL_MERCHANDISE") for d in monthly(4, day=5)])
    s = series(world)
    scope = scope_for(world.db, Audience(world.sid))
    recurring.set_choice(world.db, s["Netflix"]["id"], "cancelled")
    recurring.set_choice(world.db, s["Costco Gas"]["id"], "not_recurring")
    recurring.set_choice(world.db, s["Zoom"]["id"], "paid_back")
    assert world.db.execute("SELECT count(*) FROM transactions WHERE merchant_name = 'Zoom' AND budget_excluded = 0").fetchone()[0] == 0
    world.db.execute("UPDATE transactions SET created_at = created_at - 100")  # the history came in before the choices
    # Next month: Netflix charges anyway, Zoom charges again; a sync keeps all three choices.
    nxt = (TODAY.replace(day=1) + timedelta(days=40)).replace(day=9).isoformat()
    world.sync(conn, tok, SyncBatch(added=[txn("chk", -1_549, merchant="Netflix", date=nxt, primary="ENTERTAINMENT"),
                                           txn("chk", -1_500, merchant="Zoom", date=nxt[:8] + "03", primary="GENERAL_SERVICES")]))
    listed = {r["merchant_name"]: r for r in queries.recurring(world.db, scope, include_stale=True)}
    assert set(listed) == {"Zoom"} and listed["Zoom"]["paid_back"]
    assert world.db.execute("SELECT budget_excluded FROM transactions WHERE merchant_name = 'Zoom' ORDER BY date DESC").fetchone()[0] == 1
    [alert] = charged_after_cancel(world.db, 0)
    assert alert.title == "Charged after cancelling"
    assert charged_after_cancel(world.db, 0) == []  # once


def test_charged_after_cancel_goes_to_the_accounts_audience_and_never_for_a_hidden_one(world):
    """Sam's private card: only Sam hears about it. Her account hidden from everyone: nobody does."""
    from piglet.proactive import charged_after_cancel
    history = [txn(a, -1_549, merchant=m, date=d, primary="ENTERTAINMENT")
               for a, m in (("s-priv", "Netflix"), ("s-hid", "Hulu")) for d in monthly(4)]
    conn, tok = link_with(world, history, user=world.sam, accounts=("s-priv", "s-hid"))
    set_account_visibility(world.db, world.account_id("s-priv"), world.sam.id, "private")
    s = series(world)
    for name in ("Netflix", "Hulu"):
        recurring.set_choice(world.db, s[name]["id"], "cancelled")
    world.db.execute("UPDATE accounts SET hidden = 1 WHERE id = ?", (world.account_id("s-hid"),))
    world.db.execute("UPDATE transactions SET created_at = created_at - 100")
    world.db.commit()
    nxt = (TODAY.replace(day=1) + timedelta(days=40)).replace(day=9).isoformat()
    world.sync(conn, tok, SyncBatch(added=[txn("s-priv", -1_549, merchant="Netflix", date=nxt, primary="ENTERTAINMENT"),
                                           txn("s-hid", -1_549, merchant="Hulu", date=nxt, primary="ENTERTAINMENT")]))
    [alert] = charged_after_cancel(world.db, 0)
    assert alert.audience == Audience(world.sid, world.sam.id)
    text = world.db.execute("SELECT text FROM log_entries WHERE id = ?", (alert.entry_id,)).fetchone()[0]
    assert "Netflix" in text and "Hulu" not in text
    assert world.db.execute("SELECT count(*) FROM log_entries WHERE text LIKE '%Hulu%'").fetchone()[0] == 0


def test_a_monthly_coffee_or_burger_is_not_a_subscription(world):
    link_with(world, [txn("chk", -1_200, merchant="McDonald's", date=d, primary="FOOD_AND_DRINK",
                          detailed="FOOD_AND_DRINK_FAST_FOOD") for d in monthly(5)]
              + [txn("chk", -433, merchant="Starbucks", date=d, primary="FOOD_AND_DRINK",
                     detailed="FOOD_AND_DRINK_COFFEE") for d in monthly(5)])
    assert series(world) == {}
