"""Demo spaces: anyone signed in can try Piglet on made-up data, in a space of their own.

A demo is an ordinary space with ``kind = 'demo'`` and ``demo_for`` set to the person it's for
(at most one each). Everything the app and Piglet do works in it as in any space, over data
this module writes:

* **Jordan**, a pretend partner: a stand-in user (``users.stand_in``, an email under the
  reserved ``demo.invalid`` domain, no Google account) who can never sign in, is never pushed
  to, and is a member of this one demo only. Deleting the demo deletes Jordan.
* **Banks** with ``provider = 'demo'`` and no access token, so nothing ever syncs, refreshes,
  reconnects or removes them at Plaid (sync.py, worker.py, purge.py): a joint checking account,
  a savings account and the visitor's card (all shared), and Jordan's card, private to Jordan.
  About three months of transactions, dated back from today, go through the same code a sync
  uses (``sync._apply``: categories, transfer pairs, recurring detection).
* **Piggy banks** (Groceries, Eating out, Fun money and Home, which share Shopping), alerts
  written by the proactive jobs themselves (``proactive.*_alerts`` for this space only), a
  shared conversation where Jordan asked Piglet about eating out, with a canned reply written
  here from the database (not by the model) and a pending proposal made through the agent's own
  proposal tool, so its summary is server-written, and a welcome entry.
* **Goals** (goals.py): saving for Lisbon, money set aside from the shared accounts (a pool goal,
  with a few set-asides by each of them over three months), and paying off the visitor's Visa (with
  its card terms and monthly statements) over a daily balance history worked back from today's
  balances through the transactions, both begun three months ago. The Visa's goal is a payoff
  plan: a monthly payment, counted from the statement before it began.

Seeding is deterministic for a given (space id, today) and runs in one transaction, so a
half-made demo never exists. What a demo refuses (invites, banks, member changes) is in
spaces.py and server.py; ``retention.sweep`` deletes demos nobody has used for
``INACTIVE_DAYS``.
"""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import categories, conversation, goals, piggy_banks, proactive
from .agent_tools import TurnTools
from .db import now, transaction
from .ids import new_id
from .providers.base import ProviderAccount, ProviderTxn, SyncBatch
from .scope import Audience, scope_for
from .spaces import AccessError, User, create_space, set_account_visibility
from .sync import _apply, record_statement

PARTNER = "Jordan"
STAND_IN_DOMAIN = "demo.invalid"   # RFC 2606: never routable, and sign-in refuses it (webauth.py)
SPACE_NAME = "Demo"
INACTIVE_DAYS = 30                 # retention.sweep deletes a demo unused this long
JOINED_AGO = 86400                 # the visitor joined the demo's lived-in space a day before
TOUCH_SECONDS = 3600               # how often a visit updates last_active_at
HISTORY_DAYS = 95
LINKED_DAYS_AGO = 100              # the made-up banks were "linked" this long ago
DAY = 86400

WELCOME = (
    "**Welcome to your demo space.** Everything here is made up: the banks, the purchases and "
    f"{PARTNER}, your pretend partner. Nothing you do here touches real money or reaches anyone else.\n\n"
    "Things to try:\n"
    "- Ask Piglet: “How much did we spend eating out last month?”\n"
    "- Tap a pig to see what's in it, and sort the Target purchase waiting below.\n"
    "- The flagged pigs are goals: Lisbon holds money set aside from your accounts (try + Set aside), "
    "and the Visa fills as it's paid down.\n"
    "- Long-press a message to ask Piglet about it.\n"
    "- Start a private conversation, just you and Piglet.\n"
    f"- Answer {PARTNER}'s question about eating out, and accept or decline Piglet's suggestion.\n\n"
    f"{PARTNER} keeps one card private, so it never shows up for you: not in totals, and not in what "
    "Piglet says. Reset the demo any time from Settings."
)


class DemoError(Exception):
    """Safe to show."""


# ------------------------------------------------------------------ the space --

def demo_for(db: sqlite3.Connection, user_id: str) -> str | None:
    row = db.execute("SELECT id FROM spaces WHERE demo_for = ?", (user_id,)).fetchone()
    return row["id"] if row else None


def get_or_create(db: sqlite3.Connection, user: User, *, timezone: str = "UTC",
                  at: float | None = None) -> tuple[str, bool]:
    """This person's demo (space id, created?): the one they have, else a new, seeded one."""
    if user.stand_in or user.deleted:
        raise AccessError("not available")
    existing = demo_for(db, user.id)
    if existing:
        return existing, False
    at = time.time() if at is None else at
    try:
        with transaction(db):
            sid = create_space(db, SPACE_NAME, user, timezone=timezone, demo=True)
            seed(db, sid, user, at=at)
            # A demo is a space that was already in use: the visitor "joined" a day ago, so the
            # older alerts sit behind "Earlier", as they would for someone invited in.
            db.execute("UPDATE memberships SET joined_at = ? WHERE space_id = ? AND user_id = ?",
                       (int(at) - JOINED_AGO, sid, user.id))
    except sqlite3.IntegrityError:  # a second request made it first (spaces_demo_for is unique)
        existing = demo_for(db, user.id)
        if existing is None:
            raise
        return existing, False
    return sid, True


def touch(db: sqlite3.Connection, space_id: str, user_id: str, at: float | None = None) -> None:
    """Its owner used their demo just now (any request in it): keeps it from the 30-day sweep.
    Writes at most once an hour."""
    t = int(time.time() if at is None else at)
    row = db.execute("SELECT kind, demo_for, last_active_at FROM spaces WHERE id = ?", (space_id,)).fetchone()
    if row is None or row["kind"] != "demo" or row["demo_for"] != user_id:
        return
    if row["last_active_at"] is None or t - row["last_active_at"] >= TOUCH_SECONDS:
        with transaction(db):
            db.execute("UPDATE spaces SET last_active_at = ? WHERE id = ?", (t, space_id))


def stale(db: sqlite3.Connection, at: float) -> list[tuple[str, str]]:
    """(space id, owner id) of demos nobody has used for INACTIVE_DAYS."""
    cutoff = int(at) - INACTIVE_DAYS * DAY
    return [(r["id"], r["demo_for"]) for r in db.execute(
        "SELECT id, demo_for FROM spaces WHERE kind = 'demo' AND coalesce(last_active_at, created_at) < ?",
        (cutoff,))]


# ---------------------------------------------------------------------- seeding --

@dataclass(frozen=True)
class _T:
    account: str          # provider account id: joint | savings | card | j-card
    day: date
    amount: int           # minor units, negative = money out
    merchant: str
    primary: str | None
    detailed: str | None = None
    fresh: bool = False   # arrived "just now" (after linking), so the proactive jobs notice it
    description: str | None = None


DINING = ("Corner Taqueria", "Blue Door Café", "Luigi's Trattoria", "Noodle Bar", "Sakura Sushi",
          "Pizza Social", "Green Bowl")
GROCERY = ("Trader Joe's", "Safeway")
FOOD, GROC = "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"
SHOP = "GENERAL_MERCHANDISE"
ENT = "ENTERTAINMENT"


def _months(start: date, today: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (today.year, today.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _on(y: int, m: int, day: int) -> date:
    for d in (day, 30, 29, 28):
        try:
            return date(y, m, d)
        except ValueError:
            continue
    raise ValueError("bad day")


def plan(space_id: str, today: date) -> list[_T]:
    """The made-up history: the same for the same (space, today)."""
    rng = random.Random(hashlib.sha256(f"{space_id}:{today.isoformat()}".encode()).digest())
    start = today - timedelta(days=HISTORY_DAYS)
    this_month = (today.year, today.month)
    out: list[_T] = []

    def add(t: _T) -> None:
        if start <= t.day <= today:
            out.append(t)

    # Paychecks every other Friday, alternating between the two of them.
    friday = today - timedelta(days=(today.weekday() - 4) % 7)
    for i in range(0, HISTORY_DAYS // 7 + 1):
        d = friday - timedelta(days=7 * i)
        if i % 2 == 0:
            add(_T("joint", d, 285_000, "Brightline Studios", "INCOME", "INCOME_WAGES", description="BRIGHTLINE PAYROLL"))
        else:
            add(_T("joint", d, 241_000, "Cedar Health", "INCOME", "INCOME_WAGES", description="CEDAR HEALTH PAYROLL"))

    for y, m in _months(start, today):
        current = (y, m) == this_month
        # Bills and moving money: the same every month.
        add(_T("joint", _on(y, m, 1), -215_000, "Oakview Apartments", "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_RENT"))
        add(_T("joint", _on(y, m, 3), -50_000, "Transfer to Savings", "TRANSFER_OUT", "TRANSFER_OUT_SAVINGS"))
        add(_T("savings", _on(y, m, 3), 50_000, "Transfer from Joint Checking", "TRANSFER_IN", "TRANSFER_IN_SAVINGS"))
        add(_T("joint", _on(y, m, 18), -rng.randint(7_800, 12_400), "City Power & Light", "RENT_AND_UTILITIES",
               "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"))
        add(_T("joint", _on(y, m, 22), -6_500, "Clearwave Internet", "RENT_AND_UTILITIES",
               "RENT_AND_UTILITIES_INTERNET_AND_CABLE"))
        pay = rng.randint(80_000, 100_000)
        add(_T("joint", _on(y, m, 25), -pay, "Everyday Visa", "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
               description="EVERYDAY VISA AUTOPAY"))
        add(_T("card", _on(y, m, 25), pay, "Everyday Visa", "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
               description="PAYMENT - THANK YOU"))
        add(_T("savings", _on(y, m, 28), rng.randint(2_100, 3_400), "Interest", "INCOME", "INCOME_INTEREST_EARNED"))
        # Paying extra toward the Visa twice a month (the pay-down goal's progress).
        for day in (9, 23):
            add(_T("joint", _on(y, m, day), -35_000, "Everyday Visa", "LOAN_PAYMENTS",
                   "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", description="EVERYDAY VISA ONLINE PAYMENT"))
            add(_T("card", _on(y, m, day), 35_000, "Everyday Visa", "LOAN_PAYMENTS",
                   "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", description="ONLINE PAYMENT - THANK YOU"))
        add(_T("card", _on(y, m, 5), -4_500, "Peak Fitness", "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"))
        add(_T("card", _on(y, m, 12), -1_099, "Tunebox", ENT, "ENTERTAINMENT_MUSIC_AND_AUDIO"))
        add(_T("j-card", _on(y, m, 8), -9_500, "Yoga Loft", "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"))
        for day in (2, 5, 9, 12, 16, 19, 23, 26):  # Jordan's coffee habit, on Jordan's private card
            add(_T("j-card", _on(y, m, day), -rng.randint(450, 690), "Daily Grind Coffee", FOOD, "FOOD_AND_DRINK_COFFEE"))

        if current:
            # This month, placed through the days so far: Eating out at 84% of its $400 (the
            # budget alert and Jordan's question), everything else comfortably under.
            def frac(f: float) -> date:
                return _on(y, m, max(1, round(f * today.day)))
            for f, who, amount in ((.1, "Corner Taqueria", 2_840), (.2, "Blue Door Café", 1_675),
                                   (.3, "Luigi's Trattoria", 8_650), (.45, "Noodle Bar", 3_420),
                                   (.55, "Blue Door Café", 1_590), (.7, "Sakura Sushi", 7_260),
                                   (.85, "Corner Taqueria", 3_125), (.95, "Pizza Social", 5_040)):
                add(_T("card", frac(f), -amount, who, FOOD, "FOOD_AND_DRINK_RESTAURANT"))
            for f, who, amount in ((.15, "Trader Joe's", 8_740), (.4, "Safeway", 11_260), (.6, "Costco", 17_890),
                                   (.9, "Trader Joe's", 9_415)):
                add(_T("joint", frac(f), -amount, who, FOOD, GROC))
            add(_T("card", frac(.5), -3_200, "Cineplex", ENT, "ENTERTAINMENT_TV_AND_MOVIES"))
            add(_T("card", frac(.35), -2_499, "Bookshop on Main", SHOP, "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS"))
            add(_T("card", frac(.65), -4_135, "Target", SHOP, "GENERAL_MERCHANDISE_SUPERSTORES"))
            add(_T("joint", frac(.3), -4_620, "Shell", "TRANSPORTATION", "TRANSPORTATION_GAS"))
            add(_T("joint", frac(.8), -5_110, "Chevron", "TRANSPORTATION", "TRANSPORTATION_GAS"))
            continue

        for day in sorted(rng.sample(range(1, 29), 8)):
            add(_T("card", _on(y, m, day), -rng.randint(1_200, 7_800), rng.choice(DINING), FOOD,
                   "FOOD_AND_DRINK_RESTAURANT"))
        for i, day in enumerate((2, 9, 16, 23, 30)):
            add(_T("joint", _on(y, m, day), -rng.randint(7_000, 15_000), GROCERY[i % 2], FOOD, GROC))
        add(_T("joint", _on(y, m, 12), -rng.randint(16_000, 21_000), "Costco", FOOD, GROC))
        # Fewer than three charges a month apart anywhere: nothing here looks like a subscription.
        last_month = (y, m) == _months(start, today)[-2]
        for day, station in ((4, "Shell"), (15, "Chevron" if last_month else "Shell"), (26, "Shell")):
            add(_T("joint", _on(y, m, day), -rng.randint(3_800, 5_600), station, "TRANSPORTATION", "TRANSPORTATION_GAS"))
        add(_T("card", _on(y, m, 6 if m % 2 else 27), -rng.randint(1_800, 8_900), "Target", SHOP, "GENERAL_MERCHANDISE_SUPERSTORES"))
        if last_month:
            add(_T("card", _on(y, m, 14), -rng.randint(1_500, 4_200), "Bookshop on Main", SHOP,
                   "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS"))
        add(_T("card", _on(y, m, 21), -rng.randint(2_600, 3_800), "Cineplex", ENT, "ENTERTAINMENT_TV_AND_MOVIES"))
        # Jordan's visits wander (the 3rd, then the 17th, ...) so they never look a month apart.
        add(_T("j-card", _on(y, m, 3 if m % 2 else 17), -rng.randint(1_500, 3_000), "Bookshop on Main", SHOP,
               "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS"))

    # Last month: a return at Target (a refund, back into the piggy bank it came from).
    last_y, last_m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    add(_T("card", _on(last_y, last_m, 20), -3_299, "Target", SHOP, "GENERAL_MERCHANDISE_SUPERSTORES"))
    add(_T("card", _on(last_y, last_m, 24), 3_299, "Target", SHOP, "GENERAL_MERCHANDISE_SUPERSTORES",
           description="TARGET RETURN"))
    add(_T("card", _on(last_y, last_m, 9), -12_999, "Hearth & Home", "HOME_IMPROVEMENT", "HOME_IMPROVEMENT_FURNITURE"))

    # A new subscription: its third monthly charge just arrived (a "new recurring charge" alert).
    third = today - timedelta(days=3)
    for d, fresh in ((third - timedelta(days=61), False), (third - timedelta(days=30), False), (third, True)):
        add(_T("card", d, -1_549, "Streamly", ENT, "ENTERTAINMENT_TV_AND_MOVIES", fresh=fresh))
    # Just arrived: a flight (a large-charge alert) and a Target run nobody has sorted yet.
    add(_T("card", today - timedelta(days=2), -68_940, "Coastline Airlines", "TRAVEL", "TRAVEL_FLIGHTS", fresh=True))
    add(_T("card", today, -4_812, "Target", SHOP, "GENERAL_MERCHANDISE_SUPERSTORES", fresh=True))
    # A surprise Jordan is planning, on Jordan's private card: the visitor must never see it.
    add(_T("j-card", today - timedelta(days=6), -24_000, "Silver Thread Jewelers", SHOP,
           "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES"))
    return out


ACCOUNTS = {  # provider account id -> (name, mask, type, subtype, current, limit)
    "joint": ("Joint Checking", "4821", "depository", "checking", 684_217, None),
    "savings": ("Savings", "5678", "depository", "savings", 1_845_000, None),
    "card": ("Everyday Visa", "1234", "credit", "credit card", 412_640, 800_000),
    "j-card": ("Juniper Rewards", "5519", "credit", "credit card", 41_273, 500_000),
}

# Which piggy bank each merchant's shopping went into (Shopping feeds Fun money and Home).
SORTED = {"Target": "Home", "Bookshop on Main": "Fun money"}


def _account(pid: str) -> ProviderAccount:
    name, mask, kind, subtype, current, limit = ACCOUNTS[pid]
    return ProviderAccount(pid, name, None, mask, kind, subtype, "USD", current,
                           current if kind == "depository" else (limit - current if limit else None), limit)


def _txn(i: int, t: _T) -> ProviderTxn:
    return ProviderTxn(provider_txn_id=f"{'fresh' if t.fresh else 'demo'}-{i:04d}", provider_account_id=t.account,
                       date=t.day.isoformat(), authorized_date=t.day.isoformat(), pending=False,
                       pending_provider_txn_id=None, amount_minor=t.amount, currency="USD",
                       description=t.description or t.merchant.upper(), merchant_name=t.merchant,
                       category_primary=t.primary, category_detailed=t.detailed)


def _connection(db: sqlite3.Connection, space_id: str, owner_id: str, n: int, institution: str,
                linked_at: int, at: int) -> sqlite3.Row:
    cid = new_id("conn")
    db.execute("INSERT INTO connections (id, space_id, owner_user_id, provider, provider_item_id, institution_id, "
               "institution_name, credential_enc, status, last_synced_at, products, created_at) "
               "VALUES (?, ?, ?, 'demo', ?, NULL, ?, NULL, 'ok', ?, '[\"transactions\"]', ?)",
               (cid, space_id, owner_id, f"demo-{space_id}-{n}", institution, at, linked_at))
    return db.execute("SELECT * FROM connections WHERE id = ?", (cid,)).fetchone()


def _local(tz: str, day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(tz)).timestamp())


GOAL_DAYS_AGO = 90   # the demo's goals began this long ago
# Lisbon's set-asides: (days ago, amount, whose): $1,240 so far, ahead of pace.
LISBON_SET_ASIDES = ((88, 25_000, 0), (62, 20_000, 1), (45, 15_000, 0), (31, 20_000, 1), (14, 30_000, 0),
                     (3, 14_000, 1))
CARD_TERMS = (22.9, 3_500)  # the Visa's APR and minimum payment (liabilities)
VISA_PLAN = 50_000  # the Visa payoff plan: down $500 a month, net (comfortably under what the demo manages)
STATEMENT_DAY = 28          # the Visa's statements are issued on the 28th (due 25 days later)
STATEMENT_DAYS_BEFORE = 40  # and the card's balance history reaches back before the goal began for them


def _months_ahead(today: date, n: int) -> date:
    y, m = divmod(today.year * 12 + today.month - 1 + n, 12)
    return date(y, m + 1, 1)


def _balance_history(db: sqlite3.Connection, space_id: str, today: date) -> None:
    """A balance for every day of the history on the savings account and the visitor's card,
    worked back from today's balance through the transactions (a card's balance is what's owed,
    so a purchase raises it), as if the banks had been syncing all along. The goals draw from it."""
    for pid in ("savings", "card"):
        a = db.execute("SELECT id, type FROM accounts WHERE space_id = ? AND provider_account_id = ?",
                       (space_id, pid)).fetchone()
        current = db.execute("SELECT current_minor FROM balance_snapshots WHERE account_id = ? AND as_of_date = ?",
                             (a["id"], today.isoformat())).fetchone()[0]
        by_day: dict[str, int] = {}
        for r in db.execute("SELECT date, sum(amount_minor) FROM transactions WHERE account_id = ? AND removed_at IS NULL "
                            "GROUP BY date", (a["id"],)):
            by_day[r[0]] = r[1]
        sign = 1 if a["type"] == "depository" else -1  # money in raises savings, lowers what's owed
        balance = current
        day = today
        rows = []
        # The card's goes back further (as it stood before the history began) for its statements.
        days = HISTORY_DAYS + (STATEMENT_DAYS_BEFORE if pid == "card" else 0)
        while day > today - timedelta(days=days):
            balance -= sign * by_day.get(day.isoformat(), 0)  # the end of the day before
            day -= timedelta(days=1)
            rows.append((a["id"], day.isoformat(), balance))
        db.executemany("INSERT INTO balance_snapshots (account_id, as_of_date, current_minor) VALUES (?, ?, ?)", rows)


def _statements(db: sqlite3.Connection, space_id: str, card_id: str, today: date) -> None:
    """The Visa's monthly statements (each the balance at the end of its issue date, from the
    balance history, due 25 days later) and its card terms, as a sync would record them."""
    apr, minimum = CARD_TERMS
    first = today - timedelta(days=HISTORY_DAYS + STATEMENT_DAYS_BEFORE - 1)
    stmts = []
    for y, m in _months(first, today):
        day = _on(y, m, STATEMENT_DAY)
        if first <= day <= today:
            bal = db.execute("SELECT current_minor FROM balance_snapshots WHERE account_id = ? AND as_of_date = ?",
                             (card_id, day.isoformat())).fetchone()[0]
            stmts.append((day, bal, day + timedelta(days=goals.GRACE_DAYS)))
    for day, bal, due in stmts:
        record_statement(db, card_id, space_id, day.isoformat(), bal, due.isoformat())
    day, bal, due = stmts[-1]
    if due < today:  # the next statement's
        nxt = _months_ahead(day, 1)
        due = _on(nxt.year, nxt.month, STATEMENT_DAY) + timedelta(days=goals.GRACE_DAYS)
    paid = db.execute("SELECT date, amount_minor FROM transactions WHERE account_id = ? AND amount_minor > 0 "
                      "AND removed_at IS NULL AND merchant_name = 'Everyday Visa' ORDER BY date DESC, id DESC LIMIT 1",
                      (card_id,)).fetchone()
    db.execute("INSERT INTO liabilities (account_id, space_id, kind, apr_percent, minimum_payment_minor, "
               "next_payment_due_date, last_statement_balance_minor, last_statement_date, last_payment_minor, "
               "last_payment_date, details_json, updated_at) VALUES (?, ?, 'credit', ?, ?, ?, ?, ?, ?, ?, '{}', ?)",
               (card_id, space_id, apr, minimum, due.isoformat(), bal, day.isoformat(),
                paid["amount_minor"] if paid else None, paid["date"] if paid else None, now()))


def _goals(db: sqlite3.Connection, space_id: str, visitor_id: str, jordan_id: str, today: date) -> None:
    """Saving for Lisbon from the shared accounts (set aside a few times by each of them) and paying
    off the visitor's Visa, both begun three months ago and ahead of pace."""
    space = scope_for(db, Audience(space_id))
    acct = {pid: db.execute("SELECT id FROM accounts WHERE space_id = ? AND provider_account_id = ?",
                            (space_id, pid)).fetchone()[0] for pid in ("savings", "card")}
    _statements(db, space_id, acct["card"], today)
    began = today - timedelta(days=GOAL_DAYS_AGO)
    lisbon = goals.save(db, space_id, jordan_id, goals.clean(db, space, {
        "goal_id": None, "kind": "save", "name": "Lisbon trip", "pool": "joint", "target_minor": 300_000,
        "target_date": _months_ahead(today, 8).isoformat(), "start_date": began.isoformat()}, today), today)
    g = {"id": lisbon, "space_id": space_id}
    for ago, amount, whose in LISBON_SET_ASIDES:
        goals.record(db, g, "set_aside", amount, (visitor_id, jordan_id)[whose], today - timedelta(days=ago))
    # The Visa's goal is a payoff plan, counted from the statement before it began.
    carried = goals.carried(db, acct["card"], "credit", today)
    assert carried is not None
    base = carried.statements[carried.latest(began) or 0]
    spec = goals.clean(db, space, {"goal_id": None, "account_id": acct["card"], "start_balance_minor": base.balance,
                                   "start_date": base.day.isoformat(), "kind": "pay_down", "name": "Pay off the Visa",
                                   "target_minor": 0, "monthly_minor": VISA_PLAN}, today)
    goals.save(db, space_id, visitor_id, spec, today)


def seed(db: sqlite3.Connection, space_id: str, visitor: User, *, at: float) -> None:
    """Fill a new demo space. Call inside a transaction (get_or_create does)."""
    sp = db.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
    tz, t = sp["timezone"], int(at)
    today = datetime.fromtimestamp(at, ZoneInfo(tz)).date()
    month = today.strftime("%Y-%m")
    linked_at = t - LINKED_DAYS_AGO * DAY

    # Jordan: a stand-in who can never sign in (no Google account; a reserved domain).
    jordan_id = new_id("usr")
    db.execute("INSERT INTO users (id, email, display_name, timezone, created_at, stand_in) VALUES (?, ?, ?, ?, ?, 1)",
               (jordan_id, f"jordan+{space_id.lower()}@{STAND_IN_DOMAIN}", PARTNER, tz, t))
    db.execute("INSERT INTO memberships (space_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)",
               (space_id, jordan_id, t))

    # Banks, applied the way a sync applies them.
    txns = plan(space_id, today)
    mine = _connection(db, space_id, visitor.id, 1, "Harbor Bank", linked_at, t)
    theirs = _connection(db, space_id, jordan_id, 2, "Juniper Card", linked_at, t)
    for conn, pids in ((mine, ("joint", "savings", "card")), (theirs, ("j-card",))):
        _apply(db, conn, SyncBatch(accounts=[_account(p) for p in pids],
                                   added=[_txn(i, x) for i, x in enumerate(txns) if x.account in pids]), today)
    j_card = db.execute("SELECT id FROM accounts WHERE connection_id = ?", (theirs["id"],)).fetchone()["id"]
    set_account_visibility(db, j_card, jordan_id, "private")
    # History arrived when the banks were linked; only the "fresh" ones came in since, so the
    # proactive jobs alert about exactly those (and never about the rest, later).
    db.execute("UPDATE transactions SET created_at = ?, updated_at = ? WHERE space_id = ? AND provider_txn_id NOT LIKE 'fresh-%'",
               (linked_at, linked_at, space_id))
    for r in db.execute("SELECT id, date FROM transactions WHERE space_id = ? AND provider_txn_id LIKE 'fresh-%'",
                        (space_id,)).fetchall():
        arrived = min(t - 60, _local(tz, date.fromisoformat(r["date"]), 9))
        db.execute("UPDATE transactions SET created_at = ?, updated_at = ? WHERE id = ?", (arrived, arrived, r["id"]))
    db.execute("UPDATE recurring_series SET created_at = ?, updated_at = ? WHERE space_id = ?", (linked_at, t, space_id))

    # Piggy banks, from three months back (so past months and recaps add up).
    cats = categories.ids_by_key(db, space_id)
    spec = [("Groceries", 75_000, ["groceries"], "reset", None),
            ("Eating out", 40_000, ["dining"], "reset", None),
            ("Fun money", 15_000, ["entertainment", "shopping"], "rollover", None),
            ("Home", 20_000, ["home", "shopping"], "put_toward", "A new couch")]
    items = piggy_banks.clean(db, space_id, [
        {"piggy_bank_id": None, "name": name, "category_ids": [cats[k] for k in keys], "new_categories": [],
         "leftover": leftover, "leftover_to": to} for name, _, keys, leftover, to in spec], [s[1] for s in spec])
    pig_ids = piggy_banks.save(db, space_id, visitor.id, items, piggy_banks.add_months(month, -3), in_order=True)
    pigs = {name: pid for (name, *_), pid in zip(spec, pig_ids)}
    # Earlier shopping was sorted as it came in, by one or the other of them.
    shared = [r["id"] for r in db.execute("SELECT id FROM accounts WHERE space_id = ? AND visibility = 'shared'",
                                          (space_id,))]
    for i, r in enumerate(db.execute(
            "SELECT id, merchant_name FROM transactions WHERE space_id = ? AND category_id = ? AND provider_txn_id "
            "NOT LIKE 'fresh-%' AND account_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (space_id, cats["shopping"], json.dumps(shared))).fetchall()):
        pig = pigs.get(SORTED.get(r["merchant_name"] or "", ""))
        if pig:
            db.execute("UPDATE transactions SET piggy_bank_id = ?, piggy_bank_sorted_by = ? WHERE id = ?",
                       (pig, (visitor.id, jordan_id)[i % 2], r["id"]))

    _balance_history(db, space_id, today)
    _goals(db, space_id, visitor.id, jordan_id, today)

    # The log, as the proactive jobs write it (for this space only), oldest first.
    space_aud = Audience(space_id)
    for job, ago in ((proactive.recurring_alerts, 3 * DAY), (proactive.large_charge_alerts, 2 * DAY),
                     (proactive.goal_alerts, 6 * 3600),  # the Visa's statement, when one was just issued
                     (proactive.budget_alerts, 5 * 3600), (proactive.sort_questions, 3 * 3600)):
        for e in job(db, at, space_id):
            db.execute("UPDATE log_entries SET created_at = ? WHERE id = ?", (t - ago, e.entry_id))

    # A shared conversation: Jordan asked about eating out; Piglet's reply is written here from
    # the piggy bank's numbers (canned, not the model), with a proposal made by the agent's own tool.
    thread = conversation.create_thread(db, space_id, jordan_id, shared=True, title="Eating out this month")
    asked = conversation.add_message(db, thread, author_kind="user", author_user_id=jordan_id,
                                     text="@Piglet how are we doing on eating out this month? "
                                          "Feels like we've been out a lot.")
    eating = next(b for b in piggy_banks.status(db, scope_for(db, space_aud), month)["piggy_banks"]
                  if b["id"] == pigs["Eating out"])
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_left = (next_month - today).days
    money = lambda minor: proactive.fmt_money(minor, sp["currency"])  # noqa: E731
    text = (f"You've spent **{money(eating['spent_minor'])} of {money(eating['available_minor'])}** in Eating out "
            f"this month, with {money(eating['left_minor'])} left for the next {days_left} "
            f"day{'s' if days_left != 1 else ''}. Luigi's Trattoria and Sakura Sushi were the big ones.\n\n"
            "If $400 keeps feeling tight, I can raise Eating out to $500 a month, starting this month. "
            "Either of you can accept it below.")
    tools = TurnTools(db, scope_for(db, space_aud), thread, sp["currency"])
    proposal = tools.dispatch("propose_piggy_banks", {"start_month": month, "piggy_banks": [{
        "piggy_bank_id": pigs["Eating out"], "name": "Eating out", "monthly_amount": 500,
        "category_ids": [cats["dining"]], "new_categories": [], "leftover": "reset", "leftover_to": None}]})
    card = {"type": "proposal", "proposalId": proposal["proposal_id"], "summary": proposal["summary"],
            "status": "pending", **({"details": proposal["card"]} if proposal.get("card") else {})}
    reply = conversation.add_message(db, thread, author_kind="piglet", text=text,
                                     parts=[{"type": "text", "text": text}, card], in_reply_to=asked["id"])
    db.execute("UPDATE proposals SET message_id = ?, created_at = ? WHERE id = ?",
               (reply["id"], t - 89 * 60, proposal["proposal_id"]))
    db.execute("UPDATE messages SET created_at = ? WHERE id = ?", (t - 90 * 60, asked["id"]))
    db.execute("UPDATE messages SET created_at = ? WHERE id = ?", (t - 89 * 60, reply["id"]))
    db.execute("UPDATE threads SET created_at = ?, updated_at = ? WHERE id = ?", (t - 90 * 60, t - 89 * 60, thread["id"]))
    db.execute("UPDATE log_entries SET created_at = ? WHERE thread_id = ? AND kind = 'thread_card'",
               (t - 90 * 60, thread["id"]))

    conversation.remember(db, space_aud, "Saving for a trip to Lisbon next spring.")
    conversation.add_log_entry(db, space_aud, kind="piglet_note", author_kind="system", label="demo_welcome",
                               text=WELCOME)
    db.execute("UPDATE spaces SET last_active_at = ? WHERE id = ?", (t, space_id))
    db.execute("INSERT INTO user_profiles (user_id, last_space_id) VALUES (?, ?) ON CONFLICT (user_id) "
               "DO UPDATE SET last_space_id = excluded.last_space_id", (visitor.id, space_id))
