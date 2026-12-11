"""Goals: piggy banks measured from balances instead of from spending.

A goal is a row in ``piggy_banks`` with ``kind`` ``save`` or ``pay_down`` (migration 0021):

* **save, from a pool** (the default; ``account_id`` NULL, migration 0022): money *set aside* from
  the combined balance of a pool of checking and savings accounts, without moving any. What it
  holds is the sum of its ``goal_events`` (set aside, take back, moves between goals, a spending
  piggy bank's leftover), so its history adds up. Pools (``pool``):
  - a space goal's pool is the space's shared, ``include_in_budget``, visible depository accounts;
  - a private goal's pool is its owner's own private depository accounts, never anyone else's
    and never mixed with shared ones.
  Balances are each account's latest ``balance_snapshots`` row. **Free** money in a pool is its
  balance minus everything its goals hold, and a set-aside (by anyone, or any proposal) can only
  use free money. When spending later drops the pool below what's set aside, nothing shrinks on
  its own: each goal on it is **covered** in proportion (what it holds × balance ÷ total held),
  and the pool reports its **shortfall** so the app and Piglet can offer to rebalance.
* **save, on one account** (``account_id`` set; for people with a dedicated savings account):
  ``target_minor`` is the amount to save, by an optional ``target_date``. When the account already
  held money, Piglet asks whether to count it: ``count_existing`` counts the whole balance;
  otherwise progress is what's been added since (``balance - start_balance_minor``).
* **pay_down**: a card or loan's debt brought down to ``target_minor`` (usually 0). Progress is
  what's been paid down since it began (``start_balance_minor - owed``), where *owed* is:
  - a **loan** (mortgage, student, other): its balance, as for any account goal (no new purchases
    go on a loan; when it grows anyway the goal says so in ``note``);
  - a **credit card**: a **payoff plan** (below).

**Card payoff plans.** A card you keep using doesn't go down by one number: each month payments
take it down while new charges and interest put it back up, so a card's pay-down goal is a plan:
* It measures **what's owed now** (the card's balance, new purchases included: while a card
  carries a balance they cost interest from day one), counted from the **statement before it was
  set up** (``start_balance_minor``/``start_date`` are that statement's; for a goal set up before
  statements came through, ``evaluate`` finds it), so payments since that statement count.
  Progress is the net: payments less new charges and interest.
* It's **paid off** when nothing is carried from its statements (``Carried``: the last statement
  less the payments and credits since; one that follows a statement paid in full is in its grace
  period until it's due), even with this month's purchases on the card.
* Its **monthly amount** (``piggy_bank_amounts.amount_minor``, versioned like a piggy bank's
  amount; 0 is none) is how far to bring it down each month, *net*: payments minus new charges
  and interest. Netting needs no guess about which spending the budget covers, counts interest
  once (whichever piggy bank pays it), and shows spending that outruns the payments. It's
  measured over the **statement cycle** (since the latest statement; without one, the calendar
  month): the tile asks for it whatever the lens. With a date and no amount, it asks what the date
  takes (what's owed ÷ the months left). With an amount, progress is judged **cumulatively**
  (``to_date``): the drop since the plan began against each month's amount (the version in
  effect then) through the cycle under way, so a big payment one month covers a lean one; it's
  "behind" only on cycles already over, by more than a quarter of a month's amount. ``plan``
  reports the cycle's payments, new charges and
  interest (``card_window``), what's changed since the statement it counts from, the card's
  **typical new charges** (``typical_charges``: the last ``CHARGE_DAYS`` of purchases, a month's
  worth, interest aside) and when the amount pays it off (what's owed ÷ the amount).
* **Several cards, one plan** (``goal_accounts``, migration 0026): the first card stays
  ``account_id``; the others are rows there (``goal_cards``). All must have the same audience, and
  the goal shows only where every card is in scope (``visible_sql``); any card made private makes
  it that owner's (``audience_of``), and disconnecting any card deletes it. It measures the cards
  added up, counts from their statements (the earliest date) when they all have one, goes by
  calendar month, lists each card (``cards``) and says where extra goes first: the highest APR
  (``plan.focus``). Each card's new statement is its own news.
* A **new statement** is news for a few days (``statement_news``): proactive.py says what was paid,
  charged and added in interest since the one before, so a balance that rose says why.
* Without a statement from the last ``STATEMENT_FRESH_DAYS`` (sandbox, or a bank linked before
  card details were asked for) it counts from its balance when it was set up, and ``measure_note``
  says so.

**Funding order** (``funding_order``, migration 0025): which goal gets money first, set by
accepting ``propose_funding_order`` (the space's goals and each person's own private goals have
separate orders, never mixed). A goal **waits** while an earlier one in its order (same audience)
isn't reached (``waiting_for``, with when that's expected): it asks for nothing, has no pace and
gets no "behind" alert, and Piglet sizes amounts first to last. When one is reached, its note
names the next (``next_in_order``) and suggests moving its monthly amount there.

Account goals' numbers come from ``balance_snapshots`` (one per account per day, written by every
sync), a card's from its statements (``card_statements``, recorded by every sync) and the credits
posted to it: the latest says where it stands and when it was last updated, and the last ~90 days
give the recent pace. A pool goal's come from its events the same way (its "balance" is what it holds). A
goal's target and date are versioned with the spending amounts (``piggy_bank_amounts``), so a
change applies from now on.

**The math** (all integer minor units; rates and ratios are exact fractions, never floats):

* ``total`` = target (save) or start - target (pay_down); ``remaining`` = max(0, total - progress).
* With a date, *needed* per day = remaining ÷ days from today through the target date; per month
  ×365.25/12, per week ×7, per paycheck × the pay period's length, each rounded up and capped at
  what's remaining.
* A **lens** window (this week, this pay period, this month: piggy_views.py's lenses, not clipped
  to the month) asks for its share of what was remaining when it began: remaining at the start ×
  days of the window up to the target date ÷ days from the window's start through the target
  date (all of it when the window reaches the date). What's been put in (or paid) since the window
  began counts against it, so ``left`` = share - done. No date: progress only. A card's plan asks
  for its monthly payment instead, and counts this month's payments.
* **Pace**: on a straight line from where it started to the target on the target date; ``behind``
  when progress trails that line by more than 2% of the total.
* **Projections**: the recent pace (net change over the last ~90 days of snapshots, at least 14
  days apart) and the date it reaches the target at that pace. For pay_down with the APR
  (``liabilities``): the monthly payment that clears what's owed by the date with interest (a card:
  plus its typical new charges), and for a loan the interest at that payment versus paying only
  today's minimum, each a simple monthly-compounding estimate.

**Visibility** (tests/test_visibility.py): a goal on a shared account is the space's
(``audience_user_id`` NULL); one on a private account is private to that account's owner and can
only be set up in their private conversation. A goal is shown to an audience only when its account
is in that audience's ``Scope`` (a pool goal has none) *and* its own audience includes them
(``visible_sql``), re-evaluated on every read. So making the account private hides a space goal from
everyone but the account's owner, and making it shared never widens a private goal. A private
pool, its balance and its goals are only ever computed for its owner. Alerts go to
``audience_of``: the narrower of the two. Disconnecting the account, or its owner leaving, deletes
its goals (purge.py); disconnecting accounts in a pool only changes the pool's balance.

Members change goals by accepting Piglet's proposals (proposals.py, adjustments.py); ``clean``
validates a change when it's proposed and again when it's applied. People set money aside for a
pool goal, or take it back, themselves too (``set_aside``: a member for a space goal, only its
owner for a private one).
"""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

from . import piggy_views
from .db import now, transaction
from .ids import check_id, new_id
from .piggy_banks import NAME_MAX, fmt
from .scope import Audience, Scope, scope_for
from .spaces import AccessError, audit, require_member

KINDS = ("save", "pay_down")
ACCOUNT_TYPES = {"save": ("depository",), "pay_down": ("credit", "loan")}
MAX_GOALS = 10            # per audience (the space's, and each person's own)
POOL_TYPES = ("depository",)  # what a pool is made of: checking and savings
MAX_SET_ASIDE = 10 ** 11  # minor units: anything bigger is a typo
PACE_DAYS = 90            # the recent pace looks this far back
MIN_PACE_DAYS = 14        # and needs snapshots at least this far apart
MAX_YEARS = 30            # a target date can be at most this far away
SIM_MONTHS = 600          # interest estimates stop here ("never" at this payment)
HISTORY_POINTS = 120
STATEMENT_FRESH_DAYS = 45  # a card whose latest statement is older is measured by its balance instead
GRACE_DAYS = 25            # a statement's due date when the bank didn't report one
CARD_FALLBACK = "Measured by the current balance until the card's statement comes through."
PLAN_MEANING = ("a card payoff plan: what's owed on the card now (new purchases included: while it carries a "
                "balance they cost interest too), counted from the statement before it was set up, so payments "
                "since that statement count. It's paid off once a statement is paid in full (nothing carried)")
DAYS_PER_MONTH = Fraction(487, 16)  # 365.25 / 12
PAY_PERIOD_DAYS = {"weekly": Fraction(7), "biweekly": Fraction(14), "semimonthly": DAYS_PER_MONTH / 2,
                   "monthly": DAYS_PER_MONTH}
LENS_WORD = {"week": "this week", "pay_period": "this paycheck", "month": "this month"}
STATEMENT_NEWS_DAYS = 5    # a card plan's new statement is news for this long after its date
CHARGE_DAYS = 90           # a card's typical new charges a month: from this many days back
INTEREST_DETAILED = "BANK_FEES_INTEREST_CHARGE"  # Plaid's category for interest: not a new purchase


class GoalError(ValueError):
    """A goal change that can't be made. The message is safe to show."""


# --------------------------------------------------------------- visibility --

def visible_sql(scope: Scope, alias: str = "p") -> tuple[str, list[Any]]:
    """SQL over piggy_banks ``alias``: the goals this scope's audience may see. The account must be
    in the scope (hidden accounts never are), and a private goal only for its own person."""
    where, params = scope.sql(f"{alias}.account_id")
    more, more_params = scope.sql("ga.account_id")  # a plan's other cards must all be in scope too
    return (f"{alias}.kind != 'spend' AND ({alias}.account_id IS NULL OR {where}) AND ({alias}.audience_user_id IS NULL "
            f"OR {alias}.audience_user_id = ?) AND NOT EXISTS (SELECT 1 FROM goal_accounts ga "
            f"WHERE ga.piggy_bank_id = {alias}.id AND NOT ({more}))",
            [*params, scope.audience.user_id or "", *more_params])


def audience_of(db: sqlite3.Connection, goal: sqlite3.Row | dict[str, Any]) -> Audience | None:
    """Who a goal's notes and alerts are for, now: its own person when it's private, else its
    account's audience (the space, or the owner of an account made private since). None when the
    account is hidden or nobody can see it. A pool goal's is its own: the space, or its person
    while they're in the space."""
    if goal["account_id"] is None:
        aud = Audience(goal["space_id"], goal["audience_user_id"])
        try:
            if aud.user_id is not None:
                require_member(db, aud.space_id, aud.user_id)
        except AccessError:
            return None
        return aud
    ids = goal_cards(db, goal)
    accts = [db.execute("SELECT visibility, visibility_owner_id, hidden FROM accounts WHERE id = ?", (a,)).fetchone()
             for a in ids]
    if any(a is None or a["hidden"] for a in accts):
        return None
    # The narrowest: any card made private makes it its owner's (two owners: nobody's).
    owners = {a["visibility_owner_id"] for a in accts if a["visibility"] != "shared"}
    if goal["audience_user_id"] is not None:
        aud = Audience(goal["space_id"], goal["audience_user_id"])
    elif not owners:
        aud = Audience(goal["space_id"])
    elif len(owners) == 1:
        aud = Audience(goal["space_id"], owners.pop())
    else:
        return None
    try:
        sc = scope_for(db, aud)
        return aud if all(sc.allows(a) for a in ids) else None
    except AccessError:  # its person has left (their goals go with them; this is belt and braces)
        return None


def _and(names: list[str]) -> str:
    """"A", "A and B", "A, B and C"."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _card_row(db: sqlite3.Connection, account_id: str, cc: Carried | None, today: date) -> dict[str, Any]:
    """One card in a several-card plan: what's owed, its APR and minimum, and its latest statement."""
    a = db.execute("SELECT name, mask FROM accounts WHERE id = ?", (account_id,)).fetchone()
    bal = latest_balance(db, account_id)
    lia = _liability(db, account_id)
    i = cc.latest(today) if cc is not None else None
    st = cc.statements[i] if cc is not None and i is not None else None
    return {"account_id": account_id, "account": label({"account_name": a["name"], "mask": a["mask"]}),
            "balance_minor": bal[0] if bal else None, "apr_percent": lia["apr_percent"] if lia else None,
            "minimum_payment_minor": lia["minimum_payment_minor"] if lia else None,
            "statement": {"date": st.day.isoformat(), "balance_minor": st.balance, "due_date": st.due.isoformat(),
                          "carried_minor": cc.on(today)} if st is not None and cc is not None else None}


def goal_cards(db: sqlite3.Connection, goal: sqlite3.Row | dict[str, Any]) -> list[str]:
    """The accounts an account goal measures: its account, then a card plan's other cards."""
    if goal["account_id"] is None:
        return []
    return [goal["account_id"], *(r[0] for r in db.execute(
        "SELECT account_id FROM goal_accounts WHERE piggy_bank_id = ? ORDER BY rowid", (goal["id"],)))]


# ------------------------------------------------------------------- reads --

_SELECT = """SELECT p.*, a.name AS account_name, a.mask, a.type AS account_type, a.subtype,
                    COALESCE(a.currency, s.currency) AS currency,
                    a.visibility, a.visibility_owner_id, c.last_synced_at,
                    v.target_minor, v.target_date, v.amount_minor AS monthly_minor
             FROM piggy_banks p
             JOIN spaces s ON s.id = p.space_id
             LEFT JOIN accounts a ON a.id = p.account_id
             LEFT JOIN connections c ON c.id = a.connection_id
             JOIN piggy_bank_amounts v ON v.piggy_bank_id = p.id
              AND v.effective_from = (SELECT max(effective_from) FROM piggy_bank_amounts WHERE piggy_bank_id = p.id)"""


def rows(db: sqlite3.Connection, scope: Scope, month: str) -> list[sqlite3.Row]:
    """The goals this scope may see that exist in ``month`` (removal is by month, like piggy banks),
    in the space's order."""
    where, params = visible_sql(scope)
    return db.execute(f"{_SELECT} WHERE p.space_id = ? AND (p.removed_from IS NULL OR p.removed_from > ?) "
                      f"AND {where} ORDER BY p.position, p.id", [scope.space_id, month, *params]).fetchall()


def get(db: sqlite3.Connection, scope: Scope, goal_id: Any) -> sqlite3.Row:
    """One goal this scope may see that isn't removed (GoalError otherwise, the same for one that
    doesn't exist and one that isn't yours to see)."""
    try:
        gid = check_id(goal_id, "pig")
    except ValueError:
        raise GoalError("goal_id must be an id from the goals tool") from None
    where, params = visible_sql(scope)
    row = db.execute(f"{_SELECT} WHERE p.id = ? AND p.space_id = ? AND p.removed_from IS NULL AND {where}",
                     [gid, scope.space_id, *params]).fetchone()
    if row is None:
        raise GoalError("goal not found")
    return row


def _snapshots(db: sqlite3.Connection, account_id: str, since: str) -> list[tuple[date, int]]:
    """(date, balance) from ``since`` on, oldest first, plus the last one before it (where the
    balance stood going in)."""
    before = db.execute("SELECT as_of_date, current_minor FROM balance_snapshots WHERE account_id = ? "
                        "AND as_of_date < ? AND current_minor IS NOT NULL ORDER BY as_of_date DESC LIMIT 1",
                        (account_id, since)).fetchall()
    after = db.execute("SELECT as_of_date, current_minor FROM balance_snapshots WHERE account_id = ? "
                       "AND as_of_date >= ? AND current_minor IS NOT NULL ORDER BY as_of_date",
                       (account_id, since)).fetchall()
    return [(date.fromisoformat(r[0]), r[1]) for r in [*before, *after]]


def _snapshots_sum(db: sqlite3.Connection, account_ids: list[str], since: str) -> list[tuple[date, int]]:
    """``_snapshots`` added up over several accounts: from the first day every one has a balance,
    a point for each day any of them changed, each account at its latest balance by then."""
    if len(account_ids) == 1:
        return _snapshots(db, account_ids[0], since)
    each = [_snapshots(db, a, since) for a in account_ids]
    if not all(each):
        return []
    begin = max(sn[0][0] for sn in each)
    days = sorted({d for sn in each for d, _ in sn if d >= begin} | {begin})
    return [(d, sum(_at(sn, d) or 0 for sn in each)) for d in days]


def _latest_sum(db: sqlite3.Connection, account_ids: list[str]) -> tuple[int, str] | None:
    """The accounts' latest balances added up, as of the oldest of them; None if any has none."""
    bals = [latest_balance(db, a) for a in account_ids]
    if not bals or any(b is None for b in bals):
        return None
    return sum(b[0] for b in bals), min(b[1] for b in bals)


def _liability(db: sqlite3.Connection, account_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT apr_percent, minimum_payment_minor FROM liabilities WHERE account_id = ?",
                      (account_id,)).fetchone()


# ---------------------------------------------------------- card statements --

@dataclass(frozen=True)
class Statement:
    day: date      # its issue date
    balance: int   # what it said was owed (minor units; negative is a credit balance)
    due: date      # its payment due date (GRACE_DAYS after it when the bank didn't say)


class Carried:
    """A credit card's carried balance on any day from its first known statement: the latest
    statement on or before that day, minus the payments and credits (money into the card, by the
    day they posted) since it, never below 0 and never more than the card's balance that day. A
    statement that follows one paid in full (the credits before it covered it) carries nothing
    until its due date: it's in its grace period."""

    def __init__(self, statements: list[Statement], credits: list[tuple[date, int]],
                 snaps: list[tuple[date, int]]) -> None:
        self.statements = statements
        self._days = [d for d, _ in credits]
        self._cum = []
        total = 0
        for _, amount in credits:
            total += amount
            self._cum.append(total)
        self._snaps = snaps

    def paid(self, after: date, through: date) -> int:
        """Credits posted after ``after`` up to and including ``through``."""
        return self._upto(through) - self._upto(after)

    def _upto(self, day: date) -> int:
        i = bisect_right(self._days, day)
        return self._cum[i - 1] if i else 0

    def latest(self, day: date) -> int | None:
        """The index of the latest statement on or before ``day``."""
        i = bisect_right([s.day for s in self.statements], day)
        return i - 1 if i else None

    def raw(self, i: int, day: date) -> int:
        """Statement ``i``'s balance less what's been paid since, through ``day``."""
        s = self.statements[i]
        return max(0, s.balance - self.paid(s.day, day))

    def in_grace(self, i: int, day: date) -> bool:
        """Statement ``i`` follows one paid in full before it was issued, and isn't due yet."""
        if i == 0 or day > self.statements[i].due:
            return False
        return self.raw(i - 1, self.statements[i].day) == 0

    def on(self, day: date) -> int | None:
        i = self.latest(day)
        if i is None:
            return None
        owed = 0 if self.in_grace(i, day) else self.raw(i, day)
        bal = _at(self._snaps, day)
        return owed if bal is None else min(owed, max(0, bal))

    def series(self, since: date, through: date) -> list[tuple[date, int]]:
        """(day, carried) for every day from ``since`` (or the first statement) through ``through``."""
        if not self.statements:
            return []
        day, out = max(since, self.statements[0].day), []
        while day <= through:
            v = self.on(day)
            if v is not None:
                out.append((day, v))
            day += timedelta(days=1)
        return out


def card_statements(db: sqlite3.Connection, account_id: str, through: date) -> list[Statement]:
    """A card's statements issued on or before ``through``, oldest first."""
    out = []
    for r in db.execute("SELECT statement_date, balance_minor, due_date FROM card_statements WHERE account_id = ? "
                        "AND statement_date <= ? ORDER BY statement_date", (account_id, through.isoformat())):
        try:
            d = date.fromisoformat(r[0])
            due = date.fromisoformat(r[2]) if r[2] else d + timedelta(days=GRACE_DAYS)
        except ValueError:
            continue
        out.append(Statement(d, r[1], due))
    return out


def carried(db: sqlite3.Connection, account_id: str, account_type: str | None, today: date) -> Carried | None:
    """A credit card's carried balance, or None when it isn't a card or has no statement from the
    last STATEMENT_FRESH_DAYS (then it's measured by its balance, as a loan is)."""
    if account_type != "credit":
        return None
    sts = card_statements(db, account_id, today)
    if not sts or sts[-1].day < today - timedelta(days=STATEMENT_FRESH_DAYS):
        return None
    since = sts[0].day.isoformat()
    credits = [(date.fromisoformat(r[0]), r[1]) for r in db.execute(
        "SELECT coalesce(posted_date, date) AS d, sum(amount_minor) FROM transactions WHERE account_id = ? "
        "AND removed_at IS NULL AND amount_minor > 0 AND coalesce(posted_date, date) > ? GROUP BY d ORDER BY d",
        (account_id, since))]
    return Carried(sts, credits, _snapshots(db, account_id, since))


def owed_now(db: sqlite3.Connection, account_id: str, account_type: str | None, today: date
             ) -> tuple[int, str, Statement | None] | None:
    """What a pay-down goal on this account measures now: (owed, as of, the statement it's carried
    from, if it's a card measured that way). None when there's nothing to go on yet."""
    bal = latest_balance(db, account_id)
    c = carried(db, account_id, account_type, today)
    if c is not None:
        owed = c.on(today)
        i = c.latest(today)
        if owed is not None and i is not None:
            return owed, bal[1] if bal else today.isoformat(), c.statements[i]
    return (bal[0], bal[1], None) if bal else None


def _ids(account_ids: str | list[str]) -> str:
    return json.dumps([account_ids] if isinstance(account_ids, str) else sorted(account_ids))


def card_window(db: sqlite3.Connection, account_ids: str | list[str], first: date, last: date) -> tuple[int, int, int]:
    """(payments and credits, new charges, interest) on a card (or several) from ``first`` through
    ``last``, by the day each happened. Charges are purchases and fees; interest is counted apart."""
    r = db.execute(
        "SELECT coalesce(sum(CASE WHEN amount_minor > 0 THEN amount_minor END), 0), "
        "coalesce(sum(CASE WHEN amount_minor < 0 AND coalesce(provider_category_detailed, '') != ? THEN -amount_minor END), 0), "
        "coalesce(sum(CASE WHEN amount_minor < 0 AND provider_category_detailed = ? THEN -amount_minor END), 0) "
        "FROM transactions WHERE account_id IN (SELECT value FROM json_each(?)) AND removed_at IS NULL "
        "AND date >= ? AND date <= ?",
        (INTEREST_DETAILED, INTEREST_DETAILED, _ids(account_ids), first.isoformat(), last.isoformat())).fetchone()
    return r[0], r[1], r[2]


def typical_charges(db: sqlite3.Connection, account_id: str | list[str], today: date) -> int | None:
    """A card's new charges in a typical month (interest aside): its charges over the last
    CHARGE_DAYS (or since its first transaction, if that's at least MIN_PACE_DAYS ago), a month's worth."""
    first = db.execute("SELECT min(date) FROM transactions WHERE account_id IN (SELECT value FROM json_each(?)) "
                       "AND removed_at IS NULL", (_ids(account_id),)).fetchone()[0]
    if not first:
        return None
    since = max(date.fromisoformat(first), today - timedelta(days=CHARGE_DAYS - 1))
    days = (today - since).days + 1
    if days < MIN_PACE_DAYS:
        return None
    return round(Fraction(card_window(db, account_id, since, today)[1]) * DAYS_PER_MONTH / days)


def statement_news(db: sqlite3.Connection, g: sqlite3.Row, today: date) -> dict[str, Any] | None:
    """A card plan's statement from the last STATEMENT_NEWS_DAYS, after the one it counts from, next
    to the one before it: what was paid between them, what went on the card and the interest, so a
    balance that rose says why. With several cards, the newest such statement (``account_id`` says
    whose). None when there's no such statement."""
    if g["kind"] != "pay_down" or g["account_type"] != "credit" or g["account_id"] is None:
        return None
    news = None
    for aid in goal_cards(db, g):
        sts = card_statements(db, aid, today)
        if len(sts) < 2 or sts[-1].day < today - timedelta(days=STATEMENT_NEWS_DAYS) \
                or sts[-1].day <= date.fromisoformat(g["start_date"]):
            continue
        prev, new = sts[-2], sts[-1]
        if news is not None and new.day.isoformat() <= news["date"]:
            continue
        paid, charges, interest = card_window(db, aid, prev.day + timedelta(days=1), new.day)
        a = db.execute("SELECT name, mask FROM accounts WHERE id = ?", (aid,)).fetchone()
        news = {"account_id": aid, "account": label({"account_name": a["name"], "mask": a["mask"]}),
                "date": new.day.isoformat(), "balance_minor": new.balance, "due_date": new.due.isoformat(),
                "previous_date": prev.day.isoformat(), "previous_minor": prev.balance, "paid_minor": paid,
                "charges_minor": charges, "interest_minor": interest, "change_minor": new.balance - prev.balance}
    return news


# -------------------------------------------------------------------- pools --

@dataclass(frozen=True)
class Pool:
    """The accounts a set of pool goals draws on, and what they hold, as of now. ``owner`` None is
    the space's pool; a user id is that person's own (only ever built for them)."""
    space_id: str
    owner: str | None
    currency: str
    accounts: tuple[dict[str, Any], ...]  # id, name, mask, balance_minor, as_of
    balance_minor: int
    held: dict[str, int]                  # pool goal id -> what it holds (active goals only)

    @property
    def set_aside_minor(self) -> int:
        return sum(self.held.values())

    @property
    def free_minor(self) -> int:
        """Negative when the goals hold more than the accounts have."""
        return self.balance_minor - self.set_aside_minor

    @property
    def short_minor(self) -> int:
        return max(0, -self.free_minor)

    def covered(self, goal_id: str) -> int:
        """What a goal's set-aside is backed by: all of it, or its share of the balance when short."""
        held = self.held.get(goal_id, 0)
        total = self.set_aside_minor
        if self.short_minor == 0 or total <= 0:
            return held
        return held * max(0, self.balance_minor) // total

    @property
    def key(self) -> str:
        return "shared" if self.owner is None else "mine"

    @property
    def as_of(self) -> str | None:
        dates = [a["as_of"] for a in self.accounts if a["as_of"]]
        return min(dates) if dates else None

    def view(self) -> dict[str, Any]:
        return {"key": self.key, "currency": self.currency, "balance_minor": self.balance_minor,
                "set_aside_minor": self.set_aside_minor, "free_minor": self.free_minor,
                "short_minor": self.short_minor, "goals": len(self.held), "balance_as_of": self.as_of,
                "accounts": [label({"account_name": a["name"], "mask": a["mask"]}) for a in self.accounts]}


def pool_accounts(db: sqlite3.Connection, space_id: str, owner: str | None) -> list[sqlite3.Row]:
    """The space's pool (shared, in the budget, visible) or ``owner``'s own (their private ones),
    checking and savings only, in the space's currency, each with its latest balance."""
    who = ("a.visibility = 'shared' AND a.include_in_budget = 1" if owner is None
           else "a.visibility = 'private' AND a.visibility_owner_id = ?")
    return db.execute(
        f"""SELECT a.id, a.name, a.mask,
                   (SELECT current_minor FROM balance_snapshots b WHERE b.account_id = a.id
                    AND b.current_minor IS NOT NULL ORDER BY b.as_of_date DESC LIMIT 1) AS balance_minor,
                   (SELECT as_of_date FROM balance_snapshots b WHERE b.account_id = a.id
                    AND b.current_minor IS NOT NULL ORDER BY b.as_of_date DESC LIMIT 1) AS as_of
            FROM accounts a JOIN spaces s ON s.id = a.space_id
            WHERE a.space_id = ? AND a.hidden = 0 AND a.closed_at IS NULL AND a.currency = s.currency
              AND a.type IN ({",".join("?" * len(POOL_TYPES))}) AND {who}
            ORDER BY a.name, a.id""", [space_id, *POOL_TYPES, *([owner] if owner else [])]).fetchall()


def held(db: sqlite3.Connection, goal_id: str) -> int:
    """What a pool goal holds: the sum of its events."""
    return db.execute("SELECT coalesce(sum(amount_minor), 0) FROM goal_events WHERE piggy_bank_id = ?",
                      (goal_id,)).fetchone()[0]


def pool(db: sqlite3.Connection, space_id: str, owner: str | None) -> Pool:
    """A pool now. Callers decide who may see it: the space's is everyone's, a private one only its
    owner's (``pools_for``)."""
    cur = db.execute("SELECT currency FROM spaces WHERE id = ?", (space_id,)).fetchone()["currency"]
    accts = tuple({"id": r["id"], "name": r["name"], "mask": r["mask"], "balance_minor": r["balance_minor"] or 0,
                   "as_of": r["as_of"]} for r in pool_accounts(db, space_id, owner))
    goal_ids = [r["id"] for r in db.execute(
        "SELECT id FROM piggy_banks WHERE space_id = ? AND kind = 'save' AND account_id IS NULL "
        "AND removed_from IS NULL AND audience_user_id IS ? ORDER BY position, id", (space_id, owner))]
    return Pool(space_id, owner, cur, accts, sum(a["balance_minor"] for a in accts),
                {gid: held(db, gid) for gid in goal_ids})


def pools_for(db: sqlite3.Connection, scope: Scope, *, with_goals: bool = True) -> list[Pool]:
    """The pools this scope's audience may see: the space's, and (a private audience) their own.
    ``with_goals``: only pools that have goals on them."""
    out = [pool(db, scope.space_id, None)]
    if scope.audience.user_id is not None:
        out.append(pool(db, scope.space_id, scope.audience.user_id))
    return [p for p in out if p.held or not with_goals]


def pool_name(owner: str | None) -> str:
    return "the shared accounts" if owner is None else "your own accounts"


def _held_series(db: sqlite3.Connection, goal_id: str) -> list[tuple[date, int]]:
    """(day, what the goal held at the end of it), one per day something happened, oldest first."""
    out, total = [], 0
    for r in db.execute("SELECT on_date, sum(amount_minor) FROM goal_events WHERE piggy_bank_id = ? "
                        "GROUP BY on_date ORDER BY on_date", (goal_id,)):
        total += r[1]
        out.append((date.fromisoformat(r[0]), total))
    return out


def _require_amount(amount: Any) -> int:
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0 or amount > MAX_SET_ASIDE:
        raise GoalError("amount must be more than zero")
    return amount


def record(db: sqlite3.Connection, g: sqlite3.Row | dict[str, Any], kind: str, amount_minor: int, actor: str,
           today: date, other_goal_id: str | None = None) -> None:
    """One event on a pool goal (in the caller's transaction)."""
    db.execute("INSERT INTO goal_events (id, space_id, piggy_bank_id, kind, amount_minor, other_goal_id, actor, "
               "on_date, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (new_id("gev"), g["space_id"], g["id"], kind, amount_minor, other_goal_id, actor, today.isoformat(), now()))


def free_text(p: Pool) -> str:
    """"$1,200 is free in the shared accounts", or that nothing is."""
    if p.free_minor > 0:
        return f"{fmt(p.free_minor, p.currency)} is free in {pool_name(p.owner)}"
    if p.short_minor:
        return (f"nothing is free in {pool_name(p.owner)}: the goals there hold {fmt(p.short_minor, p.currency)} "
                "more than the accounts have")
    return f"nothing is free in {pool_name(p.owner)}"


def set_aside(db: sqlite3.Connection, scope: Scope, actor_id: str, goal_id: Any, amount_minor: Any, today: date,
              *, take_back: bool = False) -> dict[str, Any]:
    """Someone sets money aside for a pool goal, or takes some back, themselves (no proposal: they're
    the one deciding). ``scope`` is theirs (the session's), so a private goal is only its owner's to
    change. A set-aside can only use free money; a take-back can't take more than the goal holds.
    Returns the goal's pool afterwards."""
    require_member(db, scope.space_id, actor_id)
    amount = _require_amount(amount_minor)
    with transaction(db):
        g = get(db, scope, goal_id)
        if g["account_id"] is not None:
            raise GoalError(f"{g['name']} follows {label(g)}'s balance, so there's nothing to set aside")
        p = pool(db, scope.space_id, g["audience_user_id"])
        if take_back:
            have = p.held.get(g["id"], 0)
            if amount > have:
                raise GoalError(f"{g['name']} holds {fmt(have, p.currency)}, so that's the most you can take back")
            record(db, g, "take_back", -amount, actor_id, today)
        else:
            if amount > p.free_minor:
                raise GoalError(f"that's more than is free: {free_text(p)}")
            record(db, g, "set_aside", amount, actor_id, today)
        audit(db, scope.space_id, actor_id, "goal_take_back" if take_back else "goal_set_aside",
              piggy_bank_id=g["id"], amount_minor=amount)
        return pool(db, scope.space_id, g["audience_user_id"]).view()


# -------------------------------------------------------------------- math --

def progress(kind: str, start: int, count_existing: bool, balance: int) -> int:
    """Saved (save) or paid down (pay_down) so far; negative when it went the other way."""
    if kind == "save":
        return balance - (0 if count_existing else start)
    return start - balance


def total(kind: str, target: int, start: int) -> int:
    """What reaching the goal takes, in progress terms."""
    return target if kind == "save" else start - target


def _ceil_div(a: int | Fraction, b: int | Fraction) -> int:
    return math.ceil(Fraction(a) / Fraction(b))


def needed(remaining: int, today: date, target_date: date, schedule: piggy_views.PaySchedule | None = None
           ) -> dict[str, int] | None:
    """What it takes to finish on time from today: per month, week and (with a pay schedule)
    paycheck, rounded up and never more than what's remaining. None when the date has passed."""
    days = (target_date - today).days + 1
    if days <= 0:
        return None
    out = {"per_month_minor": min(remaining, _ceil_div(remaining * DAYS_PER_MONTH, days)),
           "per_week_minor": min(remaining, _ceil_div(remaining * 7, days))}
    if schedule is not None:
        out["per_paycheck_minor"] = min(remaining, _ceil_div(remaining * PAY_PERIOD_DAYS[schedule.cadence], days))
    return out


def window(lens: str, today: date, schedule: piggy_views.PaySchedule | None = None) -> tuple[date, date]:
    """This week (Monday to Sunday), this pay period, or this month, around ``today``. Unlike a
    spending lens, it isn't clipped to the month: a goal doesn't run by months."""
    if lens == "week":
        monday = today - timedelta(days=today.weekday())
        return monday, monday + timedelta(days=6)
    if lens == "pay_period" and schedule is not None:
        paid, nxt = piggy_views.paydays(schedule, today)
        return paid, nxt - timedelta(days=1)
    first = today.replace(day=1)
    return first, piggy_views._month_end(today)


def window_share(remaining_at_start: int, done: int, start: date, end: date, target_date: date) -> dict[str, int]:
    """The window's share of what was remaining when it began, what's been put in (or paid) since,
    and what's left of the share (negative: ahead)."""
    if target_date < start:  # overdue: everything, now
        share = remaining_at_start
    else:
        days_through = (target_date - start).days + 1
        days_in = (min(end, target_date) - start).days + 1
        share = _ceil_div(remaining_at_start * days_in, days_through)
    return {"share_minor": share, "done_minor": done, "left_minor": share - done}


def pay_off(balance: int, target: int, payment: int, apr_percent: float | None,
            limit: int = SIM_MONTHS) -> tuple[int, int] | None:
    """(months, interest) to bring ``balance`` down to ``target`` paying ``payment`` a month, with
    interest charged monthly at APR/12 on what's owed (an estimate: real cards compound daily and
    their minimums change). None if it never gets there at that payment."""
    rate = Fraction(Decimal(str(apr_percent or 0))) / 1200
    b, interest = balance, 0
    if b <= target:
        return 0, 0
    for month in range(1, limit + 1):
        i = round(b * rate)
        if payment <= i:
            return None
        b += i
        interest += i
        b -= min(payment, b - target)
        if b <= target:
            return month, interest
    return None


def plan_payment(balance: int, target: int, months: int, apr_percent: float | None) -> int:
    """The smallest monthly payment that brings ``balance`` to ``target`` within ``months``."""
    lo, hi = max(1, _ceil_div(balance - target, months)), balance - target + round(balance * Fraction(Decimal(str(apr_percent or 0))) / 100)
    hi = max(hi, lo)
    while lo < hi:
        mid = (lo + hi) // 2
        r = pay_off(balance, target, mid, apr_percent, months)
        if r is not None:
            hi = mid
        else:
            lo = mid + 1
    return lo


def _pace(kind: str, snaps: list[tuple[date, int]], today: date) -> tuple[Fraction, int] | None:
    """(progress per day, days measured) over the last PACE_DAYS of snapshots, or None."""
    recent = [s for s in snaps if s[0] >= today - timedelta(days=PACE_DAYS)]
    if len(recent) < 2:
        return None
    (d0, b0), (d1, b1) = recent[0], recent[-1]
    days = (d1 - d0).days
    if days < MIN_PACE_DAYS:
        return None
    change = (b1 - b0) if kind == "save" else (b0 - b1)
    return Fraction(change, days), days


def _months_after(d: date, n: int) -> date:
    """The same day ``n`` months later (clamped to the month's last day)."""
    y, m = divmod(d.month - 1 + n, 12)
    first = date(d.year + y, m + 1, 1)
    return first.replace(day=min(d.day, piggy_views._month_end(first).day))


def _next_month(d: date) -> date:
    """The same day next month (the 31st becomes the month's last day): a card's next statement."""
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return date(y, m, min(d.day, piggy_views._month_end(date(y, m, 1)).day))


def _at(snaps: list[tuple[date, int]], day: date) -> int | None:
    """The balance at the end of ``day``: the last snapshot on or before it."""
    out = None
    for d, b in snaps:
        if d <= day:
            out = b
        else:
            break
    return out


def label(row: Any) -> str:
    """An account goal's account ("Savings ••5678"); a pool goal's pool."""
    if row["account_name"] is None:
        return "the shared accounts" if row["audience_user_id"] is None else "your own accounts"
    return row["account_name"] + (f" ••{row['mask']}" if row["mask"] else "")


def short_date(d: date | str) -> str:
    """Oct 3"""
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d:%b} {d.day}"


def date_text(d: date | str) -> str:
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d:%b} {d.day}, {d.year}"


def apr_text(apr: float) -> str:
    return f"{Decimal(str(apr)).quantize(Decimal('0.01')).normalize():f}% APR"


def whole(minor: int, currency: str) -> str:
    """Rounded up to a whole dollar, for "about $410 a month"."""
    return fmt(_ceil_div(minor, 100) * 100, currency)


def evaluate(db: sqlite3.Connection, g: sqlite3.Row, today: date, *, lens: str = "month",
             schedule: piggy_views.PaySchedule | None = None, history: bool = False,
             order: bool = True) -> dict[str, Any]:
    """Everything about one goal as of ``today``: progress, pace, what's needed, the lens window's
    share and (pay_down) projections. Every figure is computed here from the database."""
    kind, cur = g["kind"], g["currency"]
    in_pool = g["account_id"] is None  # set aside from a pool: its "balance" is what it holds
    start, count = (0, True) if in_pool else (g["start_balance_minor"], bool(g["count_existing"]))
    started = date.fromisoformat(g["start_date"])
    target, target_date = g["target_minor"], (date.fromisoformat(g["target_date"]) if g["target_date"] else None)
    card = g["account_type"] == "credit"
    # A card's pay-down goal is a payoff plan ("Card payoff plans" above): it measures what's owed
    # now, from the statement before it was set up, so the payments since that statement count.
    plan = kind == "pay_down" and card and not in_pool
    cards = goal_cards(db, g) if plan else []  # a plan can cover several cards
    multi = len(cards) > 1
    ccs = {a: carried(db, a, "credit", today) for a in cards}
    cc = ccs[cards[0]] if plan and not multi else None  # one card: its statements
    base = None  # the statement it starts from (several cards: theirs, added up, from the earliest)
    if plan and all(ccs.values()):
        bases = []
        for c in ccs.values():
            i0 = c.latest(started)  # type: ignore[union-attr]
            if i0 is None or c.statements[i0].day < started - timedelta(days=STATEMENT_FRESH_DAYS):  # type: ignore[union-attr]
                break
            bases.append(c.statements[i0])  # type: ignore[union-attr]
        else:
            base = bases[0] if not multi else Statement(min(b.day for b in bases), sum(b.balance for b in bases),
                                                        max(b.due for b in bases))
            start, started = base.balance, base.day
    if plan:  # a card is paid monthly, whatever the lens
        lens = "month"
    first = min(started, today - timedelta(days=PACE_DAYS), today.replace(day=1) - timedelta(days=1))
    w_start, w_end = window(lens, today, schedule)
    the_pool = pool(db, g["space_id"], g["audience_user_id"]) if in_pool else None
    measured_by = "set_aside" if in_pool else "balance"
    current = None if in_pool else _latest_sum(db, cards) if plan else latest_balance(db, g["account_id"])
    if in_pool:
        snaps = _held_series(db, g["id"])
        if not snaps or snaps[-1][0] < today:  # it holds the same today (the pace runs to now)
            snaps.append((today, snaps[-1][1] if snaps else 0))
    else:
        snaps = _snapshots_sum(db, cards or [g["account_id"]], min(first, w_start - timedelta(days=1)).isoformat())
    latest = snaps[-1] if snaps else None
    balance = latest[1] if latest else start  # what progress is measured from
    prog = progress(kind, start, count, balance)
    tot = total(kind, target, start)
    remaining = max(0, tot - prog)
    # A card is paid off when nothing is carried from its statements (each paid in full), even
    # while this month's purchases are on it.
    on = [c.on(today) for c in ccs.values() if c is not None]
    carried_now = sum(on) if plan and len(on) == len(cards) and None not in on else None  # type: ignore[arg-type]
    reached = (tot > 0 and prog >= tot) or (carried_now is not None and carried_now <= target)
    p0 = progress(kind, start, count, start)  # where it began (save counting what was there: that)

    def prog_at(day: date) -> int:
        if day < started:
            return p0
        b = _at(snaps, day)
        return p0 if b is None else progress(kind, start, count, b)

    def since(first_day: date) -> int:
        """Progress at the start of a window beginning ``first_day``: where it stood the day before."""
        return prog_at(first_day - timedelta(days=1)) if first_day > started else p0

    out: dict[str, Any] = {
        "kind": kind, "currency": cur, "account_id": g["account_id"], "account": label(g),
        "account_type": g["account_type"], "private": g["audience_user_id"] is not None,
        "target_minor": target, "target_date": g["target_date"], "start_date": started.isoformat(),
        "start_balance_minor": start, "count_existing": count,
        "balance_minor": current[0] if current else balance,
        "balance_as_of": current[1] if current else latest[0].isoformat() if latest else None,
        "synced_at": g["last_synced_at"],
        "pool": None,
        # What progress is measured from: what a pool goal holds, else the account's balance.
        "measured_by": measured_by, "measured_minor": balance, "statement": None, "plan": None, "cards": None,
        "measure_note": CARD_FALLBACK if plan and base is None else None,
        "progress_minor": prog, "total_minor": tot, "remaining_minor": 0 if reached else remaining, "reached": reached,
        "progress_shown_minor": tot if reached else max(0, min(prog, tot)),
        "fill": 1.0 if reached or tot <= 0 else float(Fraction(max(0, min(prog, tot)), tot)),  # drawing only
    }
    if the_pool is not None:
        # What it holds, what that's backed by (all of it unless the pool is short), and the pool.
        out["balance_as_of"] = the_pool.as_of
        out["pool"] = {**the_pool.view(), "held_minor": prog, "covered_minor": the_pool.covered(g["id"])}
        out["account"] = label(g)
    if multi:  # each card: what's owed, its terms and its latest statement
        out["account"] = _and([label({"account_name": r["name"], "mask": r["mask"]}) for r in
                               (db.execute("SELECT name, mask FROM accounts WHERE id = ?", (a,)).fetchone() for a in cards)])
        out["cards"] = [_card_row(db, a, ccs[a], today) for a in cards]
    if cc is not None:
        i = cc.latest(today)
        assert i is not None
        s = cc.statements[i]
        out["statement"] = {"date": s.day.isoformat(), "balance_minor": s.balance, "due_date": s.due.isoformat(),
                            "paid_since_minor": cc.paid(s.day, today), "in_grace": cc.in_grace(i, today),
                            "carried_minor": carried_now}
    # This month so far. A loan or a balance that grew says so; a card's plan shows its month instead.
    this_month = prog - since(today.replace(day=1))
    out["this_month_minor"] = this_month
    out["note"] = None
    if this_month < 0 and not plan:
        out["note"] = (f"{fmt(-this_month, cur)} more on the loan than paid this month" if kind == "pay_down"
                       else f"{fmt(-this_month, cur)} more taken back than set aside this month" if in_pool
                       else f"{fmt(-this_month, cur)} more taken out than put in this month")
    # Pace against a straight line from the start to the target on the date.
    out["pace"] = None
    if target_date and not reached:
        span = max(1, (target_date - started).days)
        elapsed = min(span, max(0, (today - started).days))
        expected = p0 + _ceil_div((tot - p0) * elapsed, span) if tot > p0 else tot
        tolerance = max(100, tot // 50)
        out["pace"] = {"expected_minor": expected,
                       "status": "behind" if prog < expected - tolerance else "ahead" if prog > expected + tolerance
                       else "on_pace"}
    out["needed"] = needed(remaining, today, target_date, schedule) if target_date and remaining and not reached else None
    # Projections.
    proj: dict[str, Any] = {"estimate": True}
    pace = _pace(kind, [s for s in snaps if s[0] >= first], today)
    if pace is not None:
        per_day, days = pace
        proj["recent_per_month_minor"] = round(per_day * DAYS_PER_MONTH)
        proj["recent_days"] = days
        if remaining and per_day > 0:
            reach_days = _ceil_div(remaining, per_day)
            proj["reach_date"] = (today + timedelta(days=reach_days)).isoformat() if reach_days < 365 * 50 else None
    if kind == "pay_down":
        lia = None if multi else _liability(db, g["account_id"])
        apr = lia["apr_percent"] if lia else None
        minimum = lia["minimum_payment_minor"] if lia else None
        proj["apr_percent"], proj["minimum_payment_minor"] = apr, minimum
        debt = max(balance, target)
        if target_date and debt > target and (target_date - today).days > 0:
            months = max(1, _ceil_div((target_date - today).days, DAYS_PER_MONTH))
            if plan:  # a card's plan is a net reduction: interest and new charges are inside it
                pay = _ceil_div(debt - target, months)
            else:
                pay = plan_payment(debt, target, months, apr)
                if apr is not None:
                    r = pay_off(debt, target, pay, apr)
                    proj["interest_at_plan_minor"] = r[1] if r else None
            proj["plan_payment_minor"], proj["plan_months"] = pay, months
            if plan and out["needed"] is not None:
                out["needed"] = {**out["needed"], "per_month_minor": pay}
        if apr is not None and minimum and debt > target and not plan:
            r = pay_off(debt, target, minimum, apr)
            proj["minimum_never_pays_off"] = r is None
            if r is not None:
                proj["interest_at_minimum_minor"], proj["minimum_months"] = r[1], r[0]
    if plan:
        # The plan: how far to bring it down each month, net of new charges and interest
        # (``monthly_minor``, versioned like a piggy bank's amount), measured over the statement
        # cycle (since its latest statement; without one, the calendar month).
        monthly = g["monthly_minor"] or 0
        amount = monthly or proj.get("plan_payment_minor") or 0
        if cc is not None and (i := cc.latest(today)) is not None:
            last = cc.statements[i]
            c_start, c_from, c_next = last.day, last.balance, _next_month(last.day)
        else:
            c_start = today.replace(day=1)
            c_from = _at(snaps, c_start - timedelta(days=1))
            c_from, c_next = (balance if c_from is None else c_from), piggy_views._month_end(today) + timedelta(days=1)
        c_paid, c_charges, c_interest = card_window(db, cards, c_start + timedelta(days=1), today)
        down = c_from - balance
        cycle = {"start": c_start.isoformat(), "next": c_next.isoformat(), "statement": cc is not None,
                 "from_minor": c_from, "paid_minor": c_paid, "charges_minor": c_charges,
                 "interest_minor": c_interest, "down_minor": down}
        payoff = None
        if amount and not reached and balance > target:
            months = _ceil_div(balance - target, amount)
            payoff = {"months": months, "date": (today + timedelta(days=round(months * DAYS_PER_MONTH))).isoformat()}
        since_base = None
        if base is not None:
            b_paid, b_charges, b_interest = card_window(db, cards, base.day + timedelta(days=1), today)
            since_base = {"date": base.day.isoformat(), "balance_minor": base.balance, "paid_minor": b_paid,
                          "charges_minor": b_charges, "interest_minor": b_interest, "down_minor": base.balance - balance}
        # So far: the plan counts cumulatively from where it started, so a big payment one month
        # covers a lean one. It expects each month's amount (the version in effect then) by the end
        # of that month's cycle; ``expected_minor`` runs through the cycle under way, and
        # ``expected_done_minor`` through the cycles already over (what "behind" is judged on).
        to_date = None
        if monthly and not reached:
            versions = db.execute("SELECT effective_from, amount_minor FROM piggy_bank_amounts WHERE piggy_bank_id = ? "
                                  "ORDER BY effective_from", (g["id"],)).fetchall()

            def amount_on(d: date) -> int:
                m = d.strftime("%Y-%m")
                return next((v[1] for v in reversed(versions) if v[0] <= m), versions[0][1] if versions else monthly)
            expected = done = 0
            k = 0
            while True:
                c0, c1 = _months_after(started, k), _months_after(started, k + 1)
                expected += amount_on(c0)
                if c1 > today:
                    break
                done, k = expected, k + 1
            to_date = {"since": started.isoformat(), "down_minor": prog, "expected_minor": expected,
                       "expected_done_minor": done, "by": c1.isoformat(), "cycles": k + 1}
        # Several cards: extra goes to the highest APR first (the minimums on the others covered).
        focus = None
        if multi and not reached:
            owing = [c for c in out["cards"] if (c["balance_minor"] or 0) > 0 and c["apr_percent"] is not None]
            if owing:
                top = max(owing, key=lambda c: c["apr_percent"])
                focus = {"account_id": top["account_id"], "account": top["account"], "apr_percent": top["apr_percent"]}
        out["plan"] = {"monthly_minor": monthly, "amount_minor": amount, "cycle": cycle, "to_date": to_date, "focus": focus,
                       "typical_charges_minor": typical_charges(db, cards, today),
                       "payoff": payoff, "since_statement": since_base}
        if to_date is not None:  # behind only on months already over, by more than a quarter of a month
            tolerance = max(100, monthly // 4)
            out["pace"] = {"expected_minor": to_date["expected_done_minor"],
                           "status": "behind" if prog < to_date["expected_done_minor"] - tolerance
                           else "ahead" if prog > to_date["expected_minor"] + tolerance else "on_pace"}
    # The lens window: what this week / paycheck / month asks for. A card's plan asks for its
    # monthly reduction over the statement cycle, whatever the lens.
    out["period"] = None
    if plan and not reached and out["plan"]["to_date"]:
        t = out["plan"]["to_date"]
        out["period"] = {"lens": "month", "start": t["since"], "end": t["by"],
                         "days_left": max(0, (date.fromisoformat(t["by"]) - today).days),
                         "share_minor": t["expected_minor"], "done_minor": t["down_minor"],
                         "left_minor": t["expected_minor"] - t["down_minor"]}
    elif plan and not reached and out["plan"]["amount_minor"]:
        c = out["plan"]["cycle"]
        out["period"] = {"lens": "month", "start": c["start"], "end": c["next"],
                         "days_left": max(0, (date.fromisoformat(c["next"]) - today).days),
                         "share_minor": out["plan"]["amount_minor"], "done_minor": c["down_minor"],
                         "left_minor": out["plan"]["amount_minor"] - c["down_minor"]}
    elif not plan and target_date and not reached:
        at_start = since(w_start)
        out["period"] = {"lens": lens, "start": w_start.isoformat(), "end": w_end.isoformat(),
                         "days_left": max(0, (min(w_end, target_date) - today).days + 1),
                         **window_share(max(0, tot - at_start), prog - at_start, w_start, w_end, target_date)}
    out["projection"] = proj
    # Its place in the funding order: while an earlier goal isn't reached, this one waits quietly.
    out["funding_order"] = g["funding_order"]
    out["waiting_for"] = waiting_for(db, g, today) if order and not reached else None
    if out["waiting_for"] is not None:
        out["period"] = out["pace"] = out["needed"] = None
    if history:
        # Over time: what it measures (what it holds, or the account's balance), so the chart and the
        # numbers agree. A card's plan starts at the statement it counts from.
        pts = [(d, b) for d, b in snaps if d >= started]
        if base is not None and (not pts or pts[0][0] > started):
            pts.insert(0, (started, start))
        if in_pool:  # one point a day: what it held at the end of each day since it began
            days = (today - started).days
            pts = [(started + timedelta(days=i), _at(snaps, started + timedelta(days=i)) or 0) for i in range(days + 1)]
        if len(pts) > HISTORY_POINTS:
            step = len(pts) / HISTORY_POINTS
            pts = [pts[int(i * step)] for i in range(HISTORY_POINTS - 1)] + [pts[-1]]
        out["history"] = [{"date": d.isoformat(), "balance_minor": b,
                           "progress_minor": progress(kind, start, count, b)} for d, b in pts]
    return out


# ------------------------------------------------------------- funding order --

def waiting_for(db: sqlite3.Connection, g: sqlite3.Row, today: date) -> dict[str, Any] | None:
    """The earlier goal in its funding order (same audience) that isn't reached yet, with when it's
    expected to be (a card plan's payoff estimate, else its recent pace), or None. An earlier goal
    whose audience no longer matches (its account was made private) is skipped, so nothing about
    it shows to people who can't see it."""
    if g["funding_order"] is None:
        return None
    mine = audience_of(db, g)
    for r in db.execute(f"{_SELECT} WHERE p.space_id = ? AND p.kind != 'spend' AND p.removed_from IS NULL "
                        "AND p.audience_user_id IS ? AND p.funding_order < ? ORDER BY p.funding_order",
                        (g["space_id"], g["audience_user_id"], g["funding_order"])).fetchall():
        if mine is None or audience_of(db, r) != mine:
            continue
        e = evaluate(db, r, today, order=False)
        if not e["reached"]:
            until = (e["plan"]["payoff"]["date"] if e["plan"] and e["plan"]["payoff"]
                     else e["projection"].get("reach_date"))
            return {"id": r["id"], "name": r["name"], "until": until}
    return None


def next_in_order(db: sqlite3.Connection, g: sqlite3.Row) -> sqlite3.Row | None:
    """The goal after this one in its funding order, with the same audience, or None."""
    if g["funding_order"] is None:
        return None
    mine = audience_of(db, g)
    for r in db.execute("SELECT * FROM piggy_banks WHERE space_id = ? AND kind != 'spend' AND removed_from IS NULL "
                        "AND audience_user_id IS ? AND funding_order > ? ORDER BY funding_order",
                        (g["space_id"], g["audience_user_id"], g["funding_order"])).fetchall():
        if mine is not None and audience_of(db, r) == mine:
            return r
    return None


def clean_order(db: sqlite3.Connection, scope: Scope, goal_ids: Any) -> list[sqlite3.Row]:
    """Validate a funding order: goals this conversation can see, each once, all the space's or all
    one person's own (never mixed). Checked when proposed and again when applied."""
    if not isinstance(goal_ids, list) or not goal_ids or len(goal_ids) > MAX_GOALS:
        raise GoalError(f"list 1-{MAX_GOALS} goals, first to be funded first")
    rows = [get(db, scope, gid) for gid in goal_ids]
    if len({r["id"] for r in rows}) != len(rows):
        raise GoalError("each goal can be in the order once")
    if len({r["audience_user_id"] for r in rows}) > 1:
        raise GoalError("the space's goals and someone's own private goals have separate orders")
    return rows


def save_order(db: sqlite3.Connection, space_id: str, actor_id: str, rows: list[sqlite3.Row]) -> None:
    """Set the order: the listed goals 1, 2, 3...; the audience's other goals leave the order."""
    require_member(db, space_id, actor_id)
    aud_user = rows[0]["audience_user_id"]
    with transaction(db):
        db.execute("UPDATE piggy_banks SET funding_order = NULL WHERE space_id = ? AND kind != 'spend' "
                   "AND audience_user_id IS ?", (space_id, aud_user))
        for i, r in enumerate(rows, 1):
            db.execute("UPDATE piggy_banks SET funding_order = ? WHERE id = ?", (i, r["id"]))
        audit(db, space_id, actor_id, "goal_order_saved", piggy_bank_ids=[r["id"] for r in rows])


def describe_order(rows: list[sqlite3.Row]) -> str:
    """"Fund goals in this order: 1. Chase payoff, 2. Emergency fund. Each one waits until the ones
    before it are done." """
    names = ", ".join(f"{i}. {r['name']}" for i, r in enumerate(rows, 1))
    if len(rows) == 1:
        return f"Fund {rows[0]['name']} first; other goals leave the funding order."
    return f"Fund goals in this order: {names}. Each one waits until the ones before it are done."


# --------------------------------------------------------------- for the app --

def tile(db: sqlite3.Connection, g: sqlite3.Row, today: date, lens: str,
         schedule: piggy_views.PaySchedule | None, *, history: bool = False) -> dict[str, Any]:
    """A goal as a row of GET /piggy-banks, next to the spending piggy banks: their fields at zero
    (a goal has no month's amount or spending), plus ``kind`` and ``goal`` (``evaluate``)."""
    return {"id": g["id"], "name": g["name"], "kind": g["kind"], "categories": [],
            "monthly_minor": 0, "moved_minor": 0, "carried_minor": 0, "available_minor": 0, "spent_minor": 0,
            "left_minor": 0, "leftover": "reset", "leftover_to": None, "view": None,
            "goal": evaluate(db, g, today, lens=lens, schedule=schedule, history=history)}


def for_person(db: sqlite3.Connection, space_id: str, user_id: str, view: str, today: date,
               month: str | None = None) -> list[dict[str, Any]]:
    """The goals ``user_id`` sees on their home (the space's on shared accounts, and their own
    private ones), each through their lens: ``view`` month / week, or ``mine`` (their default
    lens). Only this month has goals: they're about balances now, not a month's spending. The
    person is the session's, never a parameter."""
    if month is not None and month != today.strftime("%Y-%m"):
        return []
    scope = scope_for(db, Audience(space_id, user_id))
    saved = piggy_views.saved_views(db, space_id, user_id)
    schedule = piggy_views.pay_schedule(db, user_id)
    out = []
    for g in rows(db, scope, today.strftime("%Y-%m")):
        lens = "month" if view == "month" else "week" if view == "week" else piggy_views.lens_for(saved, g["id"])
        if lens == "pay_period" and schedule is None:
            lens = "month"
        out.append(tile(db, g, today, lens, schedule))
    return out


# --------------------------------------------------------------- proposals --

POOLS = ("joint", "personal")  # propose_goal: the space's pool, or the person's own (their private accounts)


@dataclass(frozen=True)
class Spec:
    """A goal to create or change, validated. ``account_id`` None: a pool goal, whose pool is the
    space's (``audience_user_id`` None) or its person's own."""
    goal_id: str | None
    kind: str
    name: str
    account_id: str | None
    target_minor: int
    target_date: str | None
    count_existing: bool
    start_balance_minor: int
    start_date: str
    audience_user_id: str | None
    start_with_minor: int = 0  # a new pool goal: set aside this much when it's accepted
    space_id: str = ""
    monthly_minor: int = 0     # pay_down: the plan's monthly amount (0: none)
    extra_account_ids: tuple[str, ...] = ()  # a card plan's other cards (goal_accounts)
    just_this_month: bool = False  # a change to an existing goal for this month only, then back

    @property
    def in_pool(self) -> bool:
        return self.account_id is None

    def payload(self) -> dict[str, Any]:
        return {"goal_id": self.goal_id, "kind": self.kind, "name": self.name, "account_id": self.account_id,
                "target_minor": self.target_minor, "target_date": self.target_date,
                "count_existing": self.count_existing, "start_balance_minor": self.start_balance_minor,
                "start_date": self.start_date,
                **({"monthly_minor": self.monthly_minor} if self.kind == "pay_down" else {}),
                **({"extra_account_ids": list(self.extra_account_ids)} if self.extra_account_ids else {}),
                **({"just_this_month": True} if self.just_this_month else {}),
                **({"pool": "joint" if self.audience_user_id is None else "personal",
                    "start_with_minor": self.start_with_minor} if self.in_pool and not self.goal_id else {})}


def _clean_name(value: Any) -> str:
    s = " ".join(str(value or "").split())
    if not s or len(s) > NAME_MAX:
        raise GoalError(f"name must be 1-{NAME_MAX} characters")
    return s


def account_for(db: sqlite3.Connection, scope: Scope, account_id: Any) -> sqlite3.Row:
    """An account this conversation can see, for a goal. A private account outside it (someone
    else's, or yours in a shared conversation) is "not found" with what to do instead."""
    try:
        aid = check_id(account_id, "acct")
    except ValueError:
        raise GoalError("account_id must be an id from the accounts tool") from None
    if not scope.allows(aid):
        raise GoalError("account not found here. A goal on a private account can only be set up in its owner's "
                        "private conversation with Piglet")
    row = db.execute("SELECT a.*, c.last_synced_at FROM accounts a JOIN connections c ON c.id = a.connection_id "
                     "WHERE a.id = ? AND a.space_id = ?", (aid, scope.space_id)).fetchone()
    if row is None or row["closed_at"] is not None:
        raise GoalError("account not found")
    return row


def latest_balance(db: sqlite3.Connection, account_id: str) -> tuple[int, str] | None:
    row = db.execute("SELECT current_minor, as_of_date FROM balance_snapshots WHERE account_id = ? "
                     "AND current_minor IS NOT NULL ORDER BY as_of_date DESC LIMIT 1", (account_id,)).fetchone()
    return (row[0], row[1]) if row else None


def pool_owner(scope: Scope, choice: Any) -> str | None:
    """Whose pool a new pool goal draws on: the space's (``joint``, the default) or, only in a
    private conversation, its person's own (``personal``). Never from anything but the scope."""
    if choice in (None, "", "joint"):
        return None
    if choice != "personal":
        raise GoalError("pool must be joint or personal")
    if scope.audience.user_id is None:
        raise GoalError("a goal on your own accounts is private, so it can only be set up in your private "
                        "conversation with Piglet; here it can draw on the shared accounts (pool joint)")
    return scope.audience.user_id


def clean(db: sqlite3.Connection, scope: Scope, raw: dict[str, Any], today: date) -> Spec:
    """Validate a goal to create (no goal_id) or change (name, target, date) for a conversation
    with this scope. Also run on the stored payload when it's accepted: the account must still be
    visible there, a private one still its owner's conversation, the date still ahead. A new
    account goal's starting balance is what the proposal recorded (``start_balance_minor``, from the
    latest snapshot when proposed), so the summary someone accepted is what they get. A savings goal
    without an account draws on a pool (``pool``: joint, or personal in a private conversation), and
    may start with some of the pool's free money set aside (``start_with_minor``)."""
    if not isinstance(raw, dict):
        raise GoalError("a goal must be an object")
    existing = get(db, scope, raw["goal_id"]) if raw.get("goal_id") else None
    _just_this_month(raw, existing)  # only for changing one
    kind = existing["kind"] if existing else raw.get("kind")
    if kind not in KINDS:
        raise GoalError("kind must be save or pay_down")
    in_pool = (existing["account_id"] is None) if existing else (kind == "save" and not raw.get("account_id"))
    acct = None
    if in_pool:
        audience_user = existing["audience_user_id"] if existing else pool_owner(scope, raw.get("pool"))
        if existing is None and not pool_accounts(db, scope.space_id, audience_user):
            raise GoalError("there are no shared checking or savings accounts counted in the budget to set money "
                            "aside from" if audience_user is None else
                            "you have no private checking or savings accounts here to set money aside from")
    else:
        if kind == "pay_down" and not (existing or raw.get("account_id")):
            raise GoalError("a pay-down goal needs its card or loan's account_id")
        acct = account_for(db, scope, existing["account_id"] if existing else raw.get("account_id"))
        if acct["type"] not in ACCOUNT_TYPES[kind]:
            raise GoalError("a savings goal needs a checking or savings account" if kind == "save"
                            else "a pay-down goal needs a credit card or loan")
        # Who it's for comes from the account, never from an argument: a private account's goal is its
        # owner's, and only their own private conversation can set it up.
        if existing is not None:
            audience_user = existing["audience_user_id"]
        elif acct["visibility"] == "private":
            if scope.audience.user_id != acct["visibility_owner_id"]:
                raise GoalError("that account is private, so a goal on it can only be set up in its owner's private "
                                "conversation with Piglet")
            audience_user = acct["visibility_owner_id"]
        else:
            audience_user = None
    name = _clean_name(raw.get("name") or (existing["name"] if existing else ""))
    _check_name(db, scope.space_id, name, audience_user, existing["id"] if existing else None)

    target = raw.get("target_minor")
    if kind == "pay_down" and target is None:
        target = 0
    if not isinstance(target, int) or isinstance(target, bool) or target < 0:
        raise GoalError("target_amount must be zero or more")
    if kind == "save" and target <= 0:
        raise GoalError("a savings goal needs an amount to save")
    target_date = raw.get("target_date") or None
    if target_date is not None:
        try:
            td = date.fromisoformat(str(target_date))
        except ValueError:
            raise GoalError("target_date must be YYYY-MM-DD") from None
        if td <= today:
            raise GoalError("target_date must be after today")
        if td > today.replace(year=today.year + MAX_YEARS, day=min(today.day, 28)):
            raise GoalError(f"target_date must be within {MAX_YEARS} years")
        target_date = td.isoformat()

    start_with = 0
    stmt: Statement | None = None  # a new card goal: the statement what's carried comes from
    if existing is not None:
        start, start_date, count = existing["start_balance_minor"], existing["start_date"], bool(existing["count_existing"])
    elif in_pool:
        start, start_date, count = 0, raw.get("start_date") or today.isoformat(), False
        start_with = raw.get("start_with_minor") or 0
        if not isinstance(start_with, int) or isinstance(start_with, bool) or start_with < 0 or start_with > MAX_SET_ASIDE:
            raise GoalError("start_with must be zero or more")
        if start_with > target:
            raise GoalError("start_with is more than the goal's target")
        if start_with:
            p = pool(db, scope.space_id, audience_user)
            if start_with > p.free_minor:
                raise GoalError(f"can't start with {fmt(start_with, p.currency)} set aside: {free_text(p)}")
    else:
        assert acct is not None
        _check_free(db, scope, acct["id"])
        start, start_date = raw.get("start_balance_minor"), raw.get("start_date")
        if start is None:  # proposing: from the latest balance (a card's: what's carried from its statement)
            bal = (owed_now(db, acct["id"], acct["type"], today) if kind == "pay_down"
                   else latest_balance(db, acct["id"]))
            if bal is None:
                raise GoalError("there's no balance for that account yet; try again after it syncs")
            start, start_date = bal[0], today.isoformat()
            stmt = bal[2] if kind == "pay_down" else None
            if stmt is not None and bal[0] > target:
                # A card's plan counts from that statement, so the payments since it count.
                start, start_date = stmt.balance, stmt.day.isoformat()
        if not isinstance(start, int) or isinstance(start, bool):
            raise GoalError("bad starting balance")
        count = raw.get("count_existing")
        if kind == "save":
            if start > 0 and count is None:
                raise GoalError(f"{label({'account_name': acct['name'], 'mask': acct['mask']})} already holds "
                                f"{fmt(start, acct['currency'])}: ask whether that counts toward the goal, then set "
                                "count_existing")
            count = bool(count) and start > 0
            if count and start >= target:
                raise GoalError(f"the account already holds {fmt(start, acct['currency'])}, which reaches that target")
        else:
            count = False
    extras: tuple[str, ...] = tuple(goal_cards(db, existing)[1:]) if existing is not None else ()
    if existing is None and raw.get("extra_account_ids"):
        assert acct is not None
        extras = _clean_extra_cards(db, scope, acct, raw["extra_account_ids"])
        if raw.get("start_balance_minor") is None:  # proposing: all the cards, from their statements if they all have one
            sts = [owed_now(db, a, "credit", today) for a in (acct["id"], *extras)]
            if any(x is None for x in sts):
                raise GoalError("one of those cards has no balance yet; try again after it syncs")
            if all(x[2] is not None for x in sts):  # type: ignore[index]
                start = sum(x[2].balance for x in sts)  # type: ignore[union-attr,index]
                start_date = min(x[2].day for x in sts).isoformat()  # type: ignore[union-attr,index]
            else:
                start, start_date = sum(latest_balance(db, a)[0] for a in (acct["id"], *extras)), today.isoformat()  # type: ignore[index]
            stmt = None
    if kind == "pay_down" and start <= target and existing is None and acct is not None and stmt is not None:
        where, on = label({"account_name": acct["name"], "mask": acct["mask"]}), short_date(stmt.day)
        raise GoalError(f"{where} has nothing carried over from its {on} statement (it's paid in full, and new "
                        "purchases don't count), so there's nothing to pay down" if start <= 0 else
                        f"{where} carries {fmt(start, acct['currency'])} over from its {on} statement, which is "
                        "already at or below that target")
    monthly = 0
    if kind == "pay_down":
        monthly = raw.get("monthly_minor")
        if monthly is None:
            monthly = (existing["monthly_minor"] or 0) if existing is not None else 0
        if not isinstance(monthly, int) or isinstance(monthly, bool) or monthly < 0 or monthly > MAX_SET_ASIDE:
            raise GoalError("monthly_amount must be zero or more")
    elif raw.get("monthly_minor"):
        raise GoalError("monthly_amount is for pay-down goals")
    if kind == "pay_down" and start <= target:
        raise GoalError(f"the balance owed ({fmt(start, acct['currency'] if acct else '')}) is already at or below "
                        "that target")
    if existing is None:
        n = db.execute("SELECT count(*) FROM piggy_banks WHERE space_id = ? AND kind != 'spend' "
                       "AND removed_from IS NULL AND audience_user_id IS ?", (scope.space_id, audience_user)).fetchone()[0]
        if n >= MAX_GOALS:
            raise GoalError(f"at most {MAX_GOALS} goals {'each' if audience_user else 'per space'}")
    return Spec(existing["id"] if existing else None, kind, name, acct["id"] if acct else None, target, target_date,
                count, start, start_date, audience_user, start_with, scope.space_id, monthly, extras,
                _just_this_month(raw, existing))


MAX_PLAN_CARDS = 6


def _just_this_month(raw: dict[str, Any], existing: sqlite3.Row | None) -> bool:
    """A change for this month only (a tight first month: pay less toward a card, then back)."""
    if not raw.get("just_this_month"):
        return False
    if existing is None:
        raise GoalError("just_this_month is for changing an existing goal")
    return True


def _clean_extra_cards(db: sqlite3.Connection, scope: Scope, first: sqlite3.Row, raw: Any) -> tuple[str, ...]:
    """A plan's other cards: credit cards this conversation can see, each once, with the same
    audience as the first (all shared, or all the same person's private cards), on no other goal."""
    if first["type"] != "credit":
        raise GoalError("only credit cards can share one payoff plan")
    if not isinstance(raw, list) or len(raw) + 1 > MAX_PLAN_CARDS:
        raise GoalError(f"a payoff plan covers at most {MAX_PLAN_CARDS} cards")
    out: list[str] = []
    for aid in raw:
        a = account_for(db, scope, aid)
        if a["type"] != "credit":
            raise GoalError("only credit cards can share one payoff plan")
        if a["id"] == first["id"] or a["id"] in out:
            raise GoalError("each card can be in the plan once")
        if (a["visibility"], a["visibility_owner_id"] if a["visibility"] == "private" else None) != \
                (first["visibility"], first["visibility_owner_id"] if first["visibility"] == "private" else None):
            raise GoalError("a plan's cards must all be shared, or all the same person's private cards")
        _check_free(db, scope, a["id"])
        out.append(a["id"])
    return tuple(out)


def _check_name(db: sqlite3.Connection, space_id: str, name: str, audience_user: str | None,
                goal_id: str | None) -> None:
    """Names are unique among what the goal's audience sees: a space goal against the space's
    piggy banks and goals; a private one also against its person's own. Someone else's private
    goals never clash (or show)."""
    clash = db.execute("SELECT id FROM piggy_banks WHERE space_id = ? AND name = ? COLLATE NOCASE "
                       "AND removed_from IS NULL AND (audience_user_id IS NULL OR audience_user_id IS ?)",
                       (space_id, name, audience_user)).fetchone()
    if clash and clash["id"] != goal_id:
        raise GoalError(f"there's already a piggy bank called “{name}”")


def _check_free(db: sqlite3.Connection, scope: Scope, account_id: str) -> None:
    """One goal per account (several goals share money through a pool instead). Names it only if
    you can see it."""
    other = db.execute("SELECT id, name, audience_user_id FROM piggy_banks WHERE removed_from IS NULL AND "
                       "(account_id = ? OR id IN (SELECT piggy_bank_id FROM goal_accounts WHERE account_id = ?))",
                       (account_id, account_id)).fetchone()
    if other is None:
        return
    mine = other["audience_user_id"] in (None, scope.audience.user_id)
    raise GoalError(f"that account already has a goal{f' (“{other['name']}”)' if mine else ''}; change that one "
                    "instead, or set money aside from the pool")


def save(db: sqlite3.Connection, space_id: str, actor_id: str, spec: Spec, today: date, *,
         via: str | None = None) -> str:
    """Create or change a goal; a target or date change applies from this month on. A new pool
    goal's ``start_with_minor`` is set aside as it's made (by ``via``: 'proposal:<id>', else the actor),
    checked against the pool's free money again here."""
    require_member(db, space_id, actor_id)
    month = today.strftime("%Y-%m")
    with transaction(db):
        gid = spec.goal_id
        if gid is None:
            gid = new_id("pig")
            pos = db.execute("SELECT coalesce(max(position), -1) + 1 FROM piggy_banks WHERE space_id = ?",
                             (space_id,)).fetchone()[0]
            try:
                db.execute("INSERT INTO piggy_banks (id, space_id, name, position, kind, audience_user_id, account_id, "
                           "start_balance_minor, start_date, count_existing, created_by, created_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (gid, space_id, spec.name, pos, spec.kind, spec.audience_user_id, spec.account_id,
                            spec.start_balance_minor, spec.start_date, int(spec.count_existing), actor_id, now()))
            except sqlite3.IntegrityError:
                raise GoalError(f"there's already a piggy bank called “{spec.name}”") from None
            since = min(month, spec.start_date[:7])
            for aid in spec.extra_account_ids:
                db.execute("INSERT INTO goal_accounts (piggy_bank_id, account_id, space_id) VALUES (?, ?, ?)",
                           (gid, aid, space_id))
            if spec.in_pool and spec.start_with_minor:
                p = pool(db, space_id, spec.audience_user_id)
                if spec.start_with_minor > p.free_minor + p.held.get(gid, 0):
                    raise GoalError(f"can't start with {fmt(spec.start_with_minor, p.currency)} set aside: "
                                    f"{free_text(p)}")
                record(db, {"id": gid, "space_id": space_id}, "set_aside", spec.start_with_minor, via or actor_id, today)
        else:
            db.execute("UPDATE piggy_banks SET name = ? WHERE id = ?", (spec.name, gid))
            since = month
            if spec.just_this_month:
                # Next month goes back to what it was, unless something's already set for it.
                nxt = piggy_views._add_months(today, 1)
                nxt_m = f"{nxt[0]:04d}-{nxt[1]:02d}"
                prev = db.execute("SELECT * FROM piggy_bank_amounts WHERE piggy_bank_id = ? AND effective_from <= ? "
                                  "ORDER BY effective_from DESC LIMIT 1", (gid, month)).fetchone()
                if prev is not None:
                    db.execute("INSERT OR IGNORE INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, "
                               "amount_minor, target_minor, target_date, created_by, created_at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (gid, space_id, nxt_m, prev["amount_minor"], prev["target_minor"], prev["target_date"],
                                actor_id, now()))
        db.execute("INSERT INTO piggy_bank_amounts (piggy_bank_id, space_id, effective_from, amount_minor, "
                   "target_minor, target_date, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT (piggy_bank_id, effective_from) DO UPDATE SET amount_minor = excluded.amount_minor, "
                   "target_minor = excluded.target_minor, target_date = excluded.target_date, "
                   "created_by = excluded.created_by",
                   (gid, space_id, since, spec.monthly_minor, spec.target_minor, spec.target_date, actor_id, now()))
        audit(db, space_id, actor_id, "goal_saved", piggy_bank_id=gid, kind=spec.kind, effective_from=since)
    return gid


def remove(db: sqlite3.Connection, scope: Scope, actor_id: str, goal_id: str, today: date) -> None:
    """Stop a goal now (it's gone from this month on). Only one this scope can see. A pool goal's
    set-aside is free again (its events stay, so its history still adds up)."""
    require_member(db, scope.space_id, actor_id)
    with transaction(db):
        g = get(db, scope, goal_id)
        db.execute("UPDATE piggy_banks SET removed_from = ? WHERE id = ?", (today.strftime("%Y-%m"), g["id"]))
        audit(db, scope.space_id, actor_id, "goal_removed", piggy_bank_id=g["id"])


def delete(db: sqlite3.Connection, goal_ids: list[str]) -> None:
    """Delete goals outright, with everything about them (their account or their person is going:
    purge.py): versions, set-aside history, everyone's order and view rows, alerts and notes."""
    ids = json.dumps(sorted(set(goal_ids)))
    if not goal_ids:
        return
    sel = "(SELECT value FROM json_each(?))"
    db.execute(f"DELETE FROM log_entries WHERE json_extract(payload_json, '$.piggy_bank_id') IN {sel} "
               f"AND label IN ('goal_reached', 'goal_behind', 'goal_leftover', 'goal_statement')", (ids,))
    for gid in goal_ids:
        db.execute("DELETE FROM alerts_sent WHERE key LIKE ?", (f"goal:{gid}:%",))
    for table in ("piggy_bank_amounts", "piggy_bank_order", "piggy_bank_views", "goal_events", "goal_accounts"):
        db.execute(f"DELETE FROM {table} WHERE piggy_bank_id IN {sel}", (ids,))
    db.execute(f"UPDATE goal_events SET other_goal_id = NULL WHERE other_goal_id IN {sel}", (ids,))
    db.execute(f"UPDATE piggy_bank_amounts SET leftover_goal_id = NULL WHERE leftover_goal_id IN {sel}", (ids,))
    db.execute(f"DELETE FROM piggy_banks WHERE id IN {sel} AND kind != 'spend'", (ids,))


# ---------------------------------------------------------------- summaries --
# Proposal cards show these: built from validated values and database names, never model text.

def describe(db: sqlite3.Connection, spec: Spec, today: date) -> str:
    if spec.in_pool:
        return _describe_pool(db, spec, today)
    acct = db.execute("SELECT name, mask, currency, type FROM accounts WHERE id = ?", (spec.account_id,)).fetchone()
    cur = acct["currency"]
    where = label({"account_name": acct["name"], "mask": acct["mask"]})
    by = f" by {date_text(spec.target_date)}" if spec.target_date else ""
    # A change works from where the goal stands now; a new one from its starting balance.
    bal = latest_balance(db, spec.account_id)
    current = bal[0] if bal and spec.goal_id else spec.start_balance_minor
    if spec.kind == "save":
        text = f"Save {fmt(spec.target_minor, cur)} for {spec.name}{by} in {where}"
        if spec.start_balance_minor > 0 and not spec.goal_id:
            text += (f", counting the {fmt(spec.start_balance_minor, cur)} already there" if spec.count_existing
                     else f", counting from today's {fmt(spec.start_balance_minor, cur)}")
        rem = max(0, spec.target_minor - progress("save", spec.start_balance_minor, spec.count_existing, current))
        need = needed(rem, today, date.fromisoformat(spec.target_date)) if spec.target_date and rem else None
        if need:
            text += f": about {whole(need['per_month_minor'], cur)} a month"
    elif acct["type"] == "credit":
        text = _describe_card(db, spec, acct, today)
    else:
        text = f"Pay {where} down to {fmt(spec.target_minor, cur)}{by}"
        lia = _liability(db, spec.account_id)
        apr = lia["apr_percent"] if lia else None
        if spec.monthly_minor:
            text += f", paying {fmt(spec.monthly_minor, cur)} a month"
        elif spec.target_date:
            months = max(1, _ceil_div((date.fromisoformat(spec.target_date) - today).days, DAYS_PER_MONTH))
            if current > spec.target_minor:
                pay = plan_payment(current, spec.target_minor, months, apr)
                text += f": about {whole(pay, cur)} a month" + (f" at {apr_text(apr)}" if apr is not None else "")
        text += (f" ({spec.name}, {fmt(current, cur)} owed now)" if spec.goal_id
                 else f" ({spec.name}, from {fmt(spec.start_balance_minor, cur)} owed when it starts)")
    if spec.goal_id:
        old = db.execute("SELECT name FROM piggy_banks WHERE id = ?", (spec.goal_id,)).fetchone()["name"]
        text = f"{f'Just for {today:%B}, change' if spec.just_this_month else 'Change'} {old}: " + text[0].lower() + text[1:]
        if spec.just_this_month:
            was = db.execute("SELECT amount_minor FROM piggy_bank_amounts WHERE piggy_bank_id = ? AND effective_from <= ? "
                             "ORDER BY effective_from DESC LIMIT 1", (spec.goal_id, today.strftime("%Y-%m"))).fetchone()
            nxt = date(*piggy_views._add_months(today, 1), 1)
            text += (f". In {nxt:%B} it goes back to {fmt(was['amount_minor'], cur)} a month" if was and was["amount_minor"]
                     else f". In {nxt:%B} it goes back to how it was")
    if spec.audience_user_id:
        text += ". Only you will see it"
    return text + "."


def _describe_card(db: sqlite3.Connection, spec: Spec, acct: sqlite3.Row, today: date) -> str:
    """"Bring Chase ••4242 down $3,400 a month until it's paid off (Chase payoff, $30,000 owed now,
    counting from $32,000 on the Oct 7 statement): paid off around June 2027. It's on top of new
    purchases: each month's payments cover them and the interest, plus this." """
    cur = acct["currency"]
    ids = [spec.account_id, *spec.extra_account_ids]
    names = [label({"account_name": r["name"], "mask": r["mask"]}) for r in
             (db.execute("SELECT name, mask FROM accounts WHERE id = ?", (a,)).fetchone() for a in ids)]
    where = _and(names)
    goal = "it's paid off" if spec.target_minor == 0 else f"it's down to {fmt(spec.target_minor, cur)}"
    owed = _latest_sum(db, ids)  # type: ignore[arg-type]
    owed_minor = owed[0] if owed else spec.start_balance_minor
    amount = spec.monthly_minor
    if amount:
        text = f"Bring {where} down {fmt(amount, cur)} a month until {goal}"
        text += f", by {date_text(spec.target_date)}" if spec.target_date else ""
    else:
        text = f"Pay {where} {'off' if spec.target_minor == 0 else 'down to ' + fmt(spec.target_minor, cur)}"
        text += f" by {date_text(spec.target_date)}" if spec.target_date else ""
        if spec.target_date and owed_minor > spec.target_minor:
            months = max(1, _ceil_div((date.fromisoformat(spec.target_date) - today).days, DAYS_PER_MONTH))
            amount = _ceil_div(owed_minor - spec.target_minor, months)
            text += f": bringing it down about {whole(amount, cur)} a month"
    stmts = card_statements(db, spec.account_id, today) if len(ids) == 1 else []  # type: ignore[arg-type]
    base = next((st for st in reversed(stmts) if st.day.isoformat() <= spec.start_date), None)
    text += f" ({spec.name}, {fmt(owed_minor, cur)} owed now" + (
        f", counting from {fmt(base.balance, cur)} on the {short_date(base.day)} statement"
        if base is not None and not spec.goal_id else "") + ")"
    if spec.monthly_minor and owed_minor > spec.target_minor:
        months = _ceil_div(owed_minor - spec.target_minor, spec.monthly_minor)
        d = today + timedelta(days=round(months * DAYS_PER_MONTH))
        text += f": {'paid off' if spec.target_minor == 0 else 'there'} around {d:%B %Y}"
    if amount:
        text += ". It's on top of new purchases: each month's payments cover them and the interest, plus this"
    if len(ids) > 1:
        text += ". Extra goes to the card with the highest rate first, with the others' minimums paid"
    return text


def _describe_pool(db: sqlite3.Connection, spec: Spec, today: date) -> str:
    """"Save $3,000 for Lisbon trip by Jun 1, 2027, set aside from the shared accounts, starting with
    $500: about $350 a month. Nothing moves between accounts." """
    p = pool(db, spec.space_id, spec.audience_user_id)
    cur = p.currency
    by = f" by {date_text(spec.target_date)}" if spec.target_date else ""
    have = p.held.get(spec.goal_id, 0) if spec.goal_id else spec.start_with_minor
    text = f"Save {fmt(spec.target_minor, cur)} for {spec.name}{by}, set aside from {pool_name(spec.audience_user_id)}"
    if not spec.goal_id and spec.start_with_minor:
        text += f", starting with {fmt(spec.start_with_minor, cur)}"
    elif spec.goal_id:
        text += f" ({fmt(have, cur)} set aside now)"
    rem = max(0, spec.target_minor - have)
    need = needed(rem, today, date.fromisoformat(spec.target_date)) if spec.target_date and rem else None
    if need:
        text += f": about {whole(need['per_month_minor'], cur)} a month"
    if spec.goal_id:
        old = db.execute("SELECT name FROM piggy_banks WHERE id = ?", (spec.goal_id,)).fetchone()["name"]
        text = f"Change {old}: " + text[0].lower() + text[1:]
    text += ". Nothing moves between accounts"
    if spec.audience_user_id:
        text += ". Only you will see it"
    return text + "."


def describe_remove(g: sqlite3.Row) -> str:
    if g["account_id"] is None:
        return f"Stop the {g['name']} goal (what it holds is free again; nothing moves between accounts)."
    return f"Stop the {g['name']} goal on {label(g)} (the account itself doesn't change)."


def model_view(db: sqlite3.Connection, scope: Scope, today: date) -> list[dict[str, Any]]:
    """The goals tool: what this conversation's audience may see, with progress and projections,
    money as decimal strings."""
    from .agent_tools import money
    out = []
    for g in rows(db, scope, today.strftime("%Y-%m")):
        e = evaluate(db, g, today)
        cur = e["currency"]
        m = lambda v: money(v, cur)  # noqa: E731
        p = e["projection"]
        row: dict[str, Any] = {
            "id": g["id"], "name": g["name"], "kind": g["kind"],
            "only_visible_to_this_person": e["private"],
            "target": m(e["target_minor"]), "target_date": e["target_date"], "started": e["start_date"],
        }
        if e["pool"] is not None:
            row.update({
                "measured_by": f"money set aside from {pool_name(g['audience_user_id'])} (pool "
                               f"{'joint' if g['audience_user_id'] is None else 'personal'})",
                "set_aside": m(e["progress_minor"]),
                "covered": m(e["pool"]["covered_minor"]) if e["pool"]["short_minor"] else None,
            })
        else:
            st, pl = e["statement"], e["plan"]
            row.update({
                "measured_by": (PLAN_MEANING if pl is not None
                                else "account balance" + (f" ({e['measure_note']})" if e["measure_note"] else "")),
                "account": e["account"], "account_id": g["account_id"],
                "balance": m(e["balance_minor"]), "balance_as_of": e["balance_as_of"],
                **({"statement": {"date": st["date"], "balance": m(st["balance_minor"]), "due": st["due_date"],
                                  "paid_since": m(st["paid_since_minor"]),
                                  "carried_now": m(st["carried_minor"] or 0), "in_grace_period": st["in_grace"]}}
                   if st else {}),
                "counts_money_already_there": e["count_existing"] if g["kind"] == "save" else None,
                "starting_balance": m(e["start_balance_minor"]), "counted_from": e["start_date"],
                ("saved" if g["kind"] == "save" else "down_since_start" if pl is not None else "paid_down"):
                    m(e["progress_minor"]),
            })
            if pl is not None:
                c, po = pl["cycle"], pl["payoff"]
                row["plan"] = {
                    "meaning": "how far to bring the card down each month, net: payments minus new charges and "
                               "interest. To keep it, a month's payments cover what went on the card plus this",
                    "monthly_reduction": m(pl["monthly_minor"]) if pl["monthly_minor"] else None,
                    "needed_for_target_date": m(pl["amount_minor"]) if pl["amount_minor"] and not pl["monthly_minor"] else None,
                    "this_cycle": {"since": c["start"], "since_a_statement": c["statement"], "next_statement_about": c["next"],
                                   "started_at": m(c["from_minor"]), "paid": m(c["paid_minor"]),
                                   "new_charges": m(c["charges_minor"]), "interest": m(c["interest_minor"]),
                                   "down": m(c["down_minor"])},
                    "so_far": ({"since": pl["to_date"]["since"], "down": m(pl["to_date"]["down_minor"]),
                                "plan_expects_by_now": m(pl["to_date"]["expected_done_minor"]),
                                "plan_expects_by": {"date": pl["to_date"]["by"], "amount": m(pl["to_date"]["expected_minor"])}}
                               if pl["to_date"] else None),
                    "typical_new_charges_a_month": m(pl["typical_charges_minor"]) if pl["typical_charges_minor"] is not None else None,
                    "since_plan_began": ({k.removesuffix("_minor"): (m(v) if k.endswith("_minor") else v)
                                          for k, v in pl["since_statement"].items()} if pl["since_statement"] else None),
                    "payoff_estimate": {"date": po["date"], "months": po["months"]} if po else None,
                    "extra_goes_to_first": ({"account": pl["focus"]["account"], "apr": pl["focus"]["apr_percent"]}
                                            if pl["focus"] else None),
                }
            if e["cards"]:
                row["cards"] = [{"account": c["account"], "account_id": c["account_id"],
                                 "owed": m(c["balance_minor"]) if c["balance_minor"] is not None else None,
                                 "apr": c["apr_percent"],
                                 "minimum": m(c["minimum_payment_minor"]) if c["minimum_payment_minor"] is not None else None,
                                 "statement": ({"date": c["statement"]["date"], "balance": m(c["statement"]["balance_minor"]),
                                                "due": c["statement"]["due_date"]} if c["statement"] else None)}
                                for c in e["cards"]]
        row.update({
            "of": m(e["total_minor"]), "remaining": m(e["remaining_minor"]), "reached": e["reached"],
            "this_month": m(e["this_month_minor"]), "note": e["note"],
            "pace": e["pace"]["status"] if e["pace"] else None,
            "funding_order": e["funding_order"],
            "waiting_for": ({"goal": e["waiting_for"]["name"], "expected_done": e["waiting_for"]["until"]}
                            if e["waiting_for"] else None),
            "needed": {k.removesuffix("_minor"): m(v) for k, v in (e["needed"] or {}).items()} or None,
            "projection": {k.removesuffix("_minor"): (m(v) if k.endswith("_minor") and isinstance(v, int) else v)
                           for k, v in p.items()},
        })
        out.append(row)
    return out


def pools_view(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    """The goals tool's pools: each pool this conversation may see that has goals, with its total,
    what's set aside, what's free and any shortfall (money as decimal strings)."""
    from .agent_tools import money
    out = []
    for p in pools_for(db, scope):
        v = p.view()
        out.append({"pool": "joint" if p.owner is None else "personal",
                    "accounts": v["accounts"], "balance_as_of": v["balance_as_of"],
                    "total": money(p.balance_minor, p.currency), "set_aside": money(p.set_aside_minor, p.currency),
                    "free": money(max(0, p.free_minor), p.currency),
                    "short": money(p.short_minor, p.currency) if p.short_minor else None})
    return out
