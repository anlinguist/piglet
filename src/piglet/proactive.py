"""Proactive v1: Piglet's summaries and alerts, written to the log and pushed to phones.

An asyncio task on the server's loop ticks once a minute. Each job
scans state the sync and webhook paths already maintain, so nothing has to hook into
them, and claims a key in ``alerts_sent`` in the same transaction that writes its log
entry: at most once per key, even across restarts.

Jobs (docs/plans/data-model.md, "Proactive behaviour"):

* **Piggy banks**: one passes 80% or 100% of what it has this month (its amount plus moves
  and rollover). Piggy banks count only shared, in-budget accounts, so these entries are
  for the whole space.
* **Which piggy bank?**: a new purchase in a category several piggy banks share counts
  toward none until someone sorts it, so the space is asked, with a button per piggy bank
  (where the same merchant went last time first). So is a refund that didn't go back where
  the purchase it refunds was sorted (sync.py). Several from one tick share one push.
  Same rules as large charges: recent, not history imported at link time.
* **Monthly recap**: on the 3rd (late charges have posted by then), how last month's piggy
  banks ended: what was left (and where it goes), what went over. The app opens the full
  recap from the entry, then shows the refill.
* **Large charges**: one transaction of money out at or above the space's threshold
  (``spaces.large_txn_minor``), not a transfer, on a bank or card account. Only recent
  transactions that arrived after a connection's first hour, so linking a bank and
  importing its history doesn't set off alerts. Pending and posted versions of the same
  charge share a key.
* **Recurring charges** (``recurring.py``): a new subscription or bill (its third
  monthly charge, say), or a fixed-price one that went up. Same rules as large charges:
  not for history imported at link time.
* **Leftovers into goals**: a spending piggy bank whose leftover is put toward one of the space's
  pool goals (``leftover_goal_id``) has last month's leftover set aside for that goal, on the recap's
  schedule, as far as the pool has free money; at most once per piggy bank and month, with a calm
  note to the goal's audience (the space) and no push.
* **Goals** (``goals.py``): a goal reached (once per target), and, calmly, at most once a month,
  one that's behind pace (it has a date, began at least a month ago and trails the straight line
  to its target by more than 2%). For the goal's audience only (``goals.audience_of``: its own
  person when it's private, else its account's), never anyone else's log.
* **Money could run short** (``forecast.py``): each morning, when the space's shared checking is
  forecast to dip below zero within two weeks, before the next payday: once per pay period.
* **Reconnect nudges**: a connection needs its owner to sign in again. Re-armed once
  the connection is healthy again.
* **Automations** (``automations.py``): what members asked Piglet to post on a schedule, each a
  read-only log turn for the audience it was made for, at most once per scheduled day.
* **Weekly summary**: Sunday evening in the space's time zone, written by the agent in a
  log turn (read-only tools, the space audience).

Visibility: an entry's audience is the audience of the data it's about. A charge on a
private account, or a reconnect nudge, goes only to that account's or connection's
owner. Alert text is written here from database values, never by the model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anyio

from . import automations, conversation, forecast, goals, piggy_banks, queries, recurring, retention
from .agent import Agent, TurnRequest
from .chat import Hub
from .db import connect, now, transaction
from .logs import log_event
from .scope import Audience, scope_for
from .views import entry_view
from .webpush import WebPush, is_stand_in

logger = logging.getLogger(__name__)

TICK_SECONDS = 60
SWEEP_SECONDS = 3600  # retention.sweep
LARGE_RECENT_DAYS = 4
LINK_GRACE_SECONDS = 3600
RECURRING_RECENT_DAYS = 14
WEEKLY_WEEKDAY = 6  # Sunday
WEEKLY_HOUR = 18
WEEKLY_WINDOW_HOURS = 3
WEEKLY_TRIES = 3
TURN_TIMEOUT = 180.0
BUDGET_LEVELS = (100, 80)
RECAP_DAY, RECAP_HOUR, RECAP_LAST_DAY = 3, 9, 7  # the 3rd from 9:00, or by the 7th if the server was down
ALERT_ACCOUNT_TYPES = ("depository", "credit")

WEEKLY_PROMPT = (
    "Write this week's summary for the space's log. Cover the last 7 days through today: what was "
    "spent compared with the 7 days before, the top categories, anything unusual or notably large, "
    "and the piggy banks that need attention with the days left. Look everything up with tools first.\n"
    "Headline actual spending (purchases), not spending net of refunds; mention a notable refund or "
    "credit separately. For piggy banks, name only the one or two that are over or close to empty "
    "(or say they're all on track); don't list every one. Use whole dollars ($842, not $842.37).\n"
    "Format: one bold line with the headline (for example **$842 spent this week, $120 less than "
    "last week.**), then 2-4 short bullets, then at most one practical suggestion. Under 100 words. "
    "Also show one chart with show_spending: this week's spending by category (it appears under "
    "your text; don't describe it). "
    "No greeting and no sign-off. If there was no activity, say so in one line. This also goes "
    "out as a phone notification, so the first line should stand on its own."
)


# ------------------------------------------------------------------ helpers --

def fmt_money(minor: int, currency: str) -> str:
    exp = 0 if currency in ("JPY", "KRW") else 2
    value = abs(minor) / (10 ** exp)
    body = f"{value:,.0f}" if minor % (10 ** exp) == 0 else f"{value:,.{exp}f}"  # $650, $15.49
    return f"${body}" if currency == "USD" else f"{body} {currency}"


def push_preview(text: str, limit: int = 180) -> str:
    """Plain-text notification body from markdown."""
    t = re.sub(r"[*_`#>|]+", "", text)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _claim(db: sqlite3.Connection, space_id: str, key: str) -> bool:
    """Inside a transaction: True if this key was free and is now taken."""
    cur = db.execute("INSERT INTO alerts_sent (space_id, key, created_at) VALUES (?, ?, ?) "
                     "ON CONFLICT DO NOTHING", (space_id, key, now()))
    return cur.rowcount == 1


def _local_today(tz: str, at: float) -> date:
    return datetime.fromtimestamp(at, ZoneInfo(tz)).date()


@dataclass
class NewEntry:
    entry_id: str
    space_id: str
    audience: Audience
    title: str
    push: bool = True               # False: in the log only (another entry's push covers it)
    push_text: str | None = None    # instead of the entry's text
    url_query: str = ""             # added to the notification's /app/ link, e.g. "&recap=2026-09"
    # (the link always has view=log: the app opens on its log, scrolled to the newest, not on home)


# ------------------------------------------------------------- the jobs --

def _only(space_id: str | None, column: str = "s.id") -> tuple[str, tuple[str, ...]]:
    """Jobs run over every space; ``space_id`` limits one to a single space (a demo's seed)."""
    return (f" AND {column} = ?", (space_id,)) if space_id else ("", ())


def budget_alerts(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    out: list[NewEntry] = []
    only, args = _only(space_id)
    for sp in db.execute("SELECT DISTINCT s.* FROM spaces s JOIN piggy_banks p ON p.space_id = s.id "
                         "WHERE p.removed_from IS NULL AND p.kind = 'spend'" + only, args).fetchall():
        today = _local_today(sp["timezone"], at)
        month = today.strftime("%Y-%m")
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        days_left = (next_month - today).days - 1
        aud = Audience(sp["id"])
        cur = sp["currency"]
        # The first month started partway through and won't line up yet: no "running low" nudges,
        # and going over comes with what to do about it.
        first = piggy_banks.first_month(db, sp["id"]) == month
        for b in piggy_banks.status(db, scope_for(db, aud), month)["piggy_banks"]:
            have, spent = b["available_minor"], b["spent_minor"]
            pct = spent * 100 / have if have > 0 else 0
            level = next((lv for lv in BUDGET_LEVELS if pct >= lv), None)
            if level is None or (first and level != 100):
                continue
            name = b["name"]
            with transaction(db):
                if not _claim(db, sp["id"], f"pig:{month}:{b['id']}:{level}"):
                    continue
                if level == 100:  # going straight past 100% skips the 80% alert
                    _claim(db, sp["id"], f"pig:{month}:{b['id']}:80")
                    over = spent - have
                    # Piggy bank amounts read in whole dollars ("$189"), like someone would say them.
                    text = (f"You're {fmt_money(max(100, round(over, -2)), cur)} over on **{name}** this month." if over > 0
                            else f"**{name}** is empty for the rest of {today:%B}.")
                    if first:
                        text += (" It's your first month, so it won't line up yet. Piglet can move money from "
                                 "another piggy bank to cover it.")
                else:
                    rest = f"the next {days_left} days" if days_left > 1 else f"the rest of {today:%B}"
                    text = f"**{name}** is down to {fmt_money(round(have - spent, -2), cur)} for {rest}."
                eid = conversation.add_log_entry(
                    db, aud, kind="alert", label="budget_threshold", author_kind="system", text=text,
                    payload={"piggy_bank_id": b["id"], "month": month, "level": level,
                             "spent_minor": spent, "available_minor": have})
            title = "Piggy bank low" if level != 100 else "Over budget" if spent > have else "Piggy bank empty"
            out.append(NewEntry(eid, sp["id"], aud, title))
    return out


def sort_questions(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    out: list[NewEntry] = []
    only, args = _only(space_id)
    for sp in db.execute("SELECT DISTINCT s.* FROM spaces s JOIN piggy_banks p ON p.space_id = s.id "
                         "WHERE p.removed_from IS NULL AND p.kind = 'spend'" + only, args).fetchall():
        today = _local_today(sp["timezone"], at)
        since = max(today.replace(day=1), today - timedelta(days=LARGE_RECENT_DAYS)).isoformat()
        recent = db.execute(
            """SELECT t.id, t.account_id, t.provider_txn_id, t.pending_provider_txn_id FROM transactions t
               JOIN accounts a ON a.id = t.account_id JOIN connections c ON c.id = a.connection_id
               WHERE t.space_id = ? AND t.removed_at IS NULL AND t.amount_minor != 0 AND t.date >= ?
                 AND t.created_at > c.created_at + ?""", (sp["id"], since, LINK_GRACE_SECONDS)).fetchall()
        if not recent:
            continue
        aud = Audience(sp["id"])
        keys = {r["id"]: f"sort:{r['account_id']}:{r['pending_provider_txn_id'] or r['provider_txn_id']}" for r in recent}
        asked: list[NewEntry] = []
        texts: list[str] = []
        for p in reversed(piggy_banks.to_sort(db, scope_for(db, aud), today.strftime("%Y-%m"), list(keys))):  # oldest first
            if p["amount_minor"] > 0:  # a refund nothing sorted matched (sync.py)
                what = f"{fmt_money(p['amount_minor'], p['currency'])} refund from {p['merchant']}"
                text = f"Which piggy bank does the **{what}** go back to?"
            else:
                what = f"{fmt_money(-p['amount_minor'], p['currency'])} at {p['merchant']}"
                text = f"Which piggy bank was **{what}**?"
            options = sorted(p["options"], key=lambda o: o["id"] != p["suggested"])  # last time's first
            with transaction(db):
                if not _claim(db, sp["id"], keys[p["id"]]):
                    continue
                eid = conversation.add_log_entry(
                    db, aud, kind="alert", label="sort_purchase", author_kind="system",
                    text=text,
                    payload={"sort": {"transaction_id": p["id"], "category": p["category"], "date": p["date"],
                                      "merchant": p["merchant"], "amount_minor": p["amount_minor"],
                                      "options": options, "suggested": p["suggested"]}})
            asked.append(NewEntry(eid, sp["id"], aud, "Which piggy bank?"))
            texts.append(what)
        if len(asked) > 1:  # one push for the lot
            asked[0].title = f"{len(asked)} purchases to sort"
            asked[0].push_text = "; ".join(texts)
            for e in asked[1:]:
                e.push = False
        out += asked
    return out


def monthly_recaps(db: sqlite3.Connection, at: float) -> list[NewEntry]:
    out: list[NewEntry] = []
    for sp in db.execute("SELECT DISTINCT s.* FROM spaces s JOIN piggy_banks p ON p.space_id = s.id "
                         "WHERE p.kind = 'spend'").fetchall():
        local = datetime.fromtimestamp(at, ZoneInfo(sp["timezone"]))
        if not (RECAP_DAY <= local.day <= RECAP_LAST_DAY) or (local.day == RECAP_DAY and local.hour < RECAP_HOUR):
            continue
        month = piggy_banks.add_months(local.strftime("%Y-%m"), -1)
        aud = Audience(sp["id"])
        r = piggy_banks.recap(db, scope_for(db, aud), month)
        if not r["piggy_banks"]:
            continue
        cur, name = sp["currency"], datetime.strptime(month + "-15", "%Y-%m-%d").strftime("%B")
        whole = lambda minor: fmt_money(round(minor, -2), cur)  # noqa: E731  piggy banks read in whole dollars
        nxt = datetime.strptime(r["next_month"] + "-15", "%Y-%m-%d").strftime("%B")
        over = [p for p in r["piggy_banks"] if p["outcome"] == "over"]
        bits = [f"**{name} is done.** {whole(r['left_minor'])} left across your piggy banks"]
        if r["rolled_over_minor"]:
            bits.append(f", {whole(r['rolled_over_minor'])} of it rolling into {nxt}")
        text = "".join(bits) + "."
        for p in r["put_toward"]:
            if not p["goal_id"]:  # set aside for a goal by goal_leftovers, which says how much
                text += f" Put {whole(p['minor'])} toward {p['to']}."
        if over:
            text += " " + ("Over: " + ", ".join(f"{p['name']} by {whole(-p['left_minor'])}" for p in over[:3])
                           + ("." if len(over) <= 3 else f", and {len(over) - 3} more."))
        else:
            text += " Nothing went over."
        with transaction(db):
            if not _claim(db, sp["id"], f"recap:{month}"):
                continue
            eid = conversation.add_log_entry(db, aud, kind="summary", label="monthly_recap", author_kind="system",
                                             text=text, payload={"recap": month})
        out.append(NewEntry(eid, sp["id"], aud, f"{name} recap", url_query=f"&recap={month}"))
    return out


def charged_after_cancel(db: sqlite3.Connection, at: float) -> list[NewEntry]:
    """Someone said they cancelled a subscription, and it charged again anyway. Told to the
    account's audience; nobody hears about a hidden account."""
    out: list[NewEntry] = []
    rows = db.execute(
        """SELECT rs.id AS series_id, rs.merchant_name, rs.space_id, t.id AS txn_id, t.amount_minor, t.currency,
                  t.pending_provider_txn_id, t.provider_txn_id, a.id AS account_id, a.name AS account_name, a.mask,
                  a.visibility, a.visibility_owner_id
           FROM recurring_series rs
           JOIN transactions t ON t.account_id = rs.account_id AND t.recurring_series_id = rs.id
           JOIN accounts a ON a.id = rs.account_id
           WHERE rs.status = 'cancelled_by_user' AND rs.cancelled_at IS NOT NULL AND a.hidden = 0
             AND t.created_at >= rs.cancelled_at AND t.removed_at IS NULL AND t.amount_minor < 0""").fetchall()
    for r in rows:
        aud = _account_audience(r["space_id"], r)
        acct = r["account_name"] + (f" ••{r['mask']}" if r["mask"] else "")
        text = (f"**{r['merchant_name']}** charged {fmt_money(-r['amount_minor'], r['currency'])} on {acct} "
                f"after you marked it cancelled.")
        with transaction(db):
            if not _claim(db, r["space_id"], f"aftercancel:{r['series_id']}:{r['pending_provider_txn_id'] or r['provider_txn_id']}"):
                continue
            eid = conversation.add_log_entry(db, aud, kind="alert", label="charged_after_cancel", author_kind="system",
                                             text=text, payload={"transaction_id": r["txn_id"], "series_id": r["series_id"]})
        out.append(NewEntry(eid, r["space_id"], aud, "Charged after cancelling"))
    return out


def canceled_sorts(db: sqlite3.Connection, at: float) -> list[NewEntry]:
    """A "Which piggy bank?" question about a purchase that's gone (a pending charge the bank
    dropped, with nothing posted in its place) is closed as canceled, so its buttons go away.
    Returned with push off: the log updates live, nobody needs a notification."""
    out: list[NewEntry] = []
    rows = db.execute(
        """SELECT e.id, e.space_id, e.payload_json FROM log_entries e
           JOIN transactions t ON t.id = json_extract(e.payload_json, '$.sort.transaction_id')
           WHERE e.label = 'sort_purchase' AND json_extract(e.payload_json, '$.sort.answer') IS NULL
             AND json_extract(e.payload_json, '$.sort.canceled') IS NULL AND t.removed_at IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM transactions p WHERE p.account_id = t.account_id
                             AND p.pending_provider_txn_id = t.provider_txn_id AND p.removed_at IS NULL)""").fetchall()
    for r in rows:
        payload = json.loads(r["payload_json"])
        payload["sort"]["canceled"] = True
        with transaction(db):
            db.execute("UPDATE log_entries SET payload_json = ? WHERE id = ?", (json.dumps(payload), r["id"]))
        out.append(NewEntry(r["id"], r["space_id"], Audience(r["space_id"]), "", push=False))
    return out


def _account_audience(space_id: str, row: sqlite3.Row) -> Audience:
    return Audience(space_id) if row["visibility"] == "shared" else Audience(space_id, row["visibility_owner_id"])


def recurring_alerts(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    out: list[NewEntry] = []
    only, args = _only(space_id, "rs.space_id")
    rows = db.execute(
        """SELECT rs.*, a.name AS account_name, a.mask, a.visibility, a.visibility_owner_id, sp.timezone,
                  ft.created_at AS first_created, lt.created_at AS last_created, cn.created_at AS linked_at
           FROM recurring_series rs
           JOIN accounts a ON a.id = rs.account_id
           JOIN connections cn ON cn.id = a.connection_id
           JOIN spaces sp ON sp.id = rs.space_id
           LEFT JOIN transactions ft ON ft.id = rs.first_txn_id
           LEFT JOIN transactions lt ON lt.id = rs.last_txn_id
           WHERE rs.status = 'active' AND rs.detected_by = 'piglet' AND a.hidden = 0
             AND rs.not_recurring = 0 AND rs.paid_back_at IS NULL""" + only, args).fetchall()  # not dismissed or paid back
    for r in rows:
        since = (_local_today(r["timezone"], at) - timedelta(days=RECURRING_RECENT_DAYS)).isoformat()
        if (r["last_date"] or "") < since:
            continue
        aud = _account_audience(r["space_id"], r)
        acct = r["account_name"] + (f" ••{r['mask']}" if r["mask"] else "")
        cur, last, prev = r["currency"], r["last_amount_minor"], r["previous_amount_minor"]
        nxt = date.fromisoformat(r["next_expected_date"])
        alerts = []
        if r["first_created"] and r["first_created"] > r["linked_at"] + LINK_GRACE_SECONDS:
            amount = ("about " if r["amount_kind"] == "variable" else "") + fmt_money(last, cur)
            alerts.append((f"recurring_new:{r['id']}", "New recurring charge",
                           f"**{r['merchant_name']}** looks like a new {r['cadence']} charge, {amount} on {acct}. "
                           f"Next one around {nxt:%b} {nxt.day}."))
        if (r["amount_kind"] == "fixed" and prev and last - prev >= max(100, prev * 3 // 100)
                and r["last_created"] and r["last_created"] > r["linked_at"] + LINK_GRACE_SECONDS):
            alerts.append((f"recurring_price:{r['id']}:{r['last_txn_id']}", "Price went up",
                           f"**{r['merchant_name']}** went up from {fmt_money(prev, cur)} to {fmt_money(last, cur)}."))
        for key, title, text in alerts:
            with transaction(db):
                if not _claim(db, r["space_id"], key):
                    continue
                eid = conversation.add_log_entry(
                    db, aud, kind="alert", label="recurring_change", author_kind="system", text=text,
                    payload={"recurring_series_id": r["id"],
                             "monthly_minor": recurring.monthly_minor(r["cadence"], last)})
            out.append(NewEntry(eid, r["space_id"], aud, title))
    return out


def large_charge_alerts(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    out: list[NewEntry] = []
    only, args = _only(space_id, "id")
    for sp in db.execute("SELECT * FROM spaces WHERE large_txn_minor > 0" + only, args).fetchall():
        since = (_local_today(sp["timezone"], at) - timedelta(days=LARGE_RECENT_DAYS)).isoformat()
        rows = db.execute(
            f"""SELECT t.id, t.date, t.pending, t.amount_minor, t.currency, t.merchant_name, t.raw_description,
                       t.provider_txn_id, t.pending_provider_txn_id, a.id AS account_id, a.name AS account_name,
                       a.mask, a.visibility, a.visibility_owner_id
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                JOIN connections c ON c.id = a.connection_id
                LEFT JOIN categories cat ON cat.id = t.category_id
                WHERE t.space_id = ? AND t.removed_at IS NULL AND t.is_transfer = 0
                  AND t.amount_minor <= -? AND t.date >= ? AND t.created_at > c.created_at + ?
                  AND a.hidden = 0 AND a.type IN ({",".join("?" * len(ALERT_ACCOUNT_TYPES))})
                  AND (cat.grp IS NULL OR cat.grp NOT IN ('transfer', 'income'))
                ORDER BY t.id""",
            (sp["id"], sp["large_txn_minor"], since, LINK_GRACE_SECONDS, *ALERT_ACCOUNT_TYPES)).fetchall()
        for t in rows:
            charge = t["pending_provider_txn_id"] or t["provider_txn_id"]
            aud = _account_audience(sp["id"], t)
            who = t["merchant_name"] or t["raw_description"]
            acct = t["account_name"] + (f" ••{t['mask']}" if t["mask"] else "")
            text = (f"**{fmt_money(t['amount_minor'], t['currency'])}** at **{who}** on {acct}"
                    + (", still pending." if t["pending"] else "."))
            with transaction(db):
                if not _claim(db, sp["id"], f"large:{t['account_id']}:{charge}"):
                    continue
                eid = conversation.add_log_entry(db, aud, kind="alert", label="large_txn", author_kind="system",
                                                 text=text, payload={"transaction_id": t["id"]})
            out.append(NewEntry(eid, sp["id"], aud, "Large charge"))
    return out


GOAL_BEHIND_AFTER_DAYS = 30   # a goal younger than this is never "behind"
GOAL_BEHIND_DAY = 10          # and it's said no earlier in the month than this


def goal_alerts(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    out: list[NewEntry] = []
    only, args = _only(space_id, "p.space_id")
    for g in db.execute("SELECT p.id, p.space_id, p.account_id, p.audience_user_id, s.timezone FROM piggy_banks p "
                        "JOIN spaces s ON s.id = p.space_id WHERE p.kind != 'spend' AND p.removed_from IS NULL"
                        + only, args).fetchall():
        aud = goals.audience_of(db, g)
        if aud is None:  # its account is hidden: nobody hears about it
            continue
        today = _local_today(g["timezone"], at)
        try:
            row = goals.get(db, scope_for(db, aud), g["id"])
        except goals.GoalError:
            continue
        e = goals.evaluate(db, row, today)
        cur, name = e["currency"], row["name"]
        payload = {"piggy_bank_id": row["id"], **({"account_id": row["account_id"]} if row["account_id"] else {})}
        if e["reached"]:
            key, label, title = f"goal:{row['id']}:reached:{e['target_minor']}", "goal_reached", "Goal reached"
            text = (f"**{name}** is done: {fmt_money(e['progress_minor'], cur)} set aside."
                    if row["account_id"] is None else
                    f"**{name}** is done: {fmt_money(e['progress_minor'], cur)} saved in {e['account']}."
                    if row["kind"] == "save" else
                    f"**{name}** is done: {e['account']} is paid off. Paying each statement in full keeps it that way."
                    if e["plan"] is not None and e["target_minor"] == 0 else
                    f"**{name}** is done: {e['account']} carries no more than {fmt_money(e['target_minor'], cur)} "
                    "over from its statement." if e["plan"] is not None else
                    f"**{name}** is done: {e['account']} is down to {fmt_money(e['measured_minor'], cur)}.")
            nxt = goals.next_in_order(db, row)
            if nxt is not None:  # the money it was taking can go to the next goal in the funding order
                monthly = e["plan"]["monthly_minor"] if e["plan"] else 0
                text += (f" Next in the funding order: **{nxt['name']}**. "
                         + (f"Ask Piglet to put the {fmt_money(monthly, cur)} a month toward it."
                            if monthly else "Ask Piglet how much a month to put toward it."))
        elif (news := goals.statement_news(db, row, today)) is not None:
            many = e["cards"] is not None  # several cards: each card's statement is its own news
            key = f"goal:{row['id']}:statement:{news['date']}" + (f":{news['account_id']}" if many else "")
            label, title = "goal_statement", "New statement"
            text = _statement_text(name, news["account"], news, cur)
            if many and e["plan"]["focus"]:
                text += f" Extra goes to {e['plan']['focus']['account']} first: its rate is the highest."
            if e["plan"] and e["plan"]["monthly_minor"]:
                text += f" The plan brings it down {fmt_money(e['plan']['monthly_minor'], cur)} a month"
                t = e["plan"]["to_date"]
                if t is not None:  # so far, counted from where the plan began
                    down, due = t["down_minor"], t["expected_done_minor"]
                    text += (f": since {goals.short_date(t['since'])} it's "
                             f"{f'down {fmt_money(down, cur)}' if down >= 0 else f'up {fmt_money(-down, cur)}'}, "
                             f"{'ahead of' if down > due else 'short of' if down < due else 'right at'} the "
                             f"{fmt_money(due, cur)} expected by now.")
                else:
                    text += "."
        elif (e["pace"] and e["pace"]["status"] == "behind" and today.day >= GOAL_BEHIND_DAY
              and (today - date.fromisoformat(row["start_date"])).days >= GOAL_BEHIND_AFTER_DAYS):
            key, label, title = f"goal:{row['id']}:behind:{today:%Y-%m}", "goal_behind", "Goal behind pace"
            done = "set aside" if row["account_id"] is None else "saved" if row["kind"] == "save" else "paid down"
            text = (f"**{name}** is a little behind: {fmt_money(e['progress_shown_minor'], cur)} of "
                    f"{fmt_money(e['total_minor'], cur)} {done}.")
            if e["needed"]:
                text += (f" About {goals.whole(e['needed']['per_month_minor'], cur)} a month from here gets there "
                         f"by {goals.date_text(row['target_date'])}.")
        else:
            continue
        with transaction(db):
            if not _claim(db, row["space_id"], key):
                continue
            eid = conversation.add_log_entry(db, aud, kind="alert", label=label, author_kind="system", text=text,
                                             payload=payload)
        out.append(NewEntry(eid, row["space_id"], aud, title))
    return out


def _statement_text(name: str, account: str, n: dict[str, Any], cur: str) -> str:
    """"New statement for **Chase payoff**: $30,412, due Nov 4. Since the Oct 7 statement you paid
    $5,000, $2,867 of new charges went on the card and interest added $405, so it's $1,728 lower." """
    m = lambda v: fmt_money(v, cur)  # noqa: E731
    text = (f"New {account} statement for **{name}**: {m(n['balance_minor'])}, due "
            f"{goals.short_date(n['due_date'])}. Since the {goals.short_date(n['previous_date'])} statement ")
    parts = [f"you paid {m(n['paid_minor'])}" if n["paid_minor"] else "nothing was paid",
             f"{m(n['charges_minor'])} of new charges went on the card" if n["charges_minor"] else "nothing new went on it"]
    if n["interest_minor"]:
        parts.append(f"interest added {m(n['interest_minor'])}")
    text += ", ".join(parts[:-1]) + " and " + parts[-1]
    change = n["change_minor"]
    text += (f", so it's {m(-change)} lower." if change < 0 else f", so it's {m(change)} higher." if change > 0
             else ", so it's where it was.")
    return text


def goal_leftovers(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    """Last month's leftover in each piggy bank put toward a pool goal, set aside for it: on the
    recap's schedule (the 3rd from 9:00, through the 7th), capped by the pool's free money, at most
    once per piggy bank and month (claimed with the event). The note is calm: in the log, no push."""
    out: list[NewEntry] = []
    only, args = _only(space_id)
    for sp in db.execute("SELECT DISTINCT s.* FROM spaces s JOIN piggy_bank_amounts a ON a.space_id = s.id "
                         "WHERE a.leftover_goal_id IS NOT NULL" + only, args).fetchall():
        local = datetime.fromtimestamp(at, ZoneInfo(sp["timezone"]))
        if not (RECAP_DAY <= local.day <= RECAP_LAST_DAY) or (local.day == RECAP_DAY and local.hour < RECAP_HOUR):
            continue
        month = piggy_banks.add_months(local.strftime("%Y-%m"), -1)
        aud = Audience(sp["id"])
        cur = sp["currency"]
        for b in piggy_banks.status(db, scope_for(db, aud), month)["piggy_banks"]:
            gid = b["leftover_goal_id"]
            if not gid or b["leftover"] != "put_toward":
                continue
            left = b["left_minor"]
            with transaction(db):
                if not _claim(db, sp["id"], f"leftover:{month}:{b['id']}"):
                    continue
                g = db.execute("SELECT * FROM piggy_banks WHERE id = ? AND space_id = ? AND kind = 'save' "
                               "AND account_id IS NULL AND audience_user_id IS NULL AND removed_from IS NULL",
                               (gid, sp["id"])).fetchone()
                if g is None or left <= 0:  # gone, or nothing left: nothing to say
                    continue
                p = goals.pool(db, sp["id"], None)
                amount = max(0, min(left, p.free_minor))
                name, goal = b["name"], g["name"]
                when = datetime.strptime(month + "-15", "%Y-%m-%d").strftime("%B")
                if amount:
                    goals.record(db, g, "leftover", amount, f"leftover:{b['id']}", local.date())
                if amount == left:
                    text = f"**{name}** had {fmt_money(left, cur)} left in {when}, so it's set aside for **{goal}**."
                elif amount:
                    text = (f"**{name}** had {fmt_money(left, cur)} left in {when}. {fmt_money(amount, cur)} of it was "
                            f"free in your accounts, so that's set aside for **{goal}**.")
                else:
                    text = (f"**{name}** had {fmt_money(left, cur)} left in {when}, but nothing was free in your "
                            f"accounts to set aside for **{goal}**.")
                eid = conversation.add_log_entry(db, aud, kind="piglet_note", label="goal_leftover", author_kind="system",
                                                 text=text, payload={"piggy_bank_id": g["id"], "from_piggy_bank_id": b["id"],
                                                                     "month": month, "amount_minor": amount})
            out.append(NewEntry(eid, sp["id"], aud, "Leftovers set aside", push=False))
    return out


FORECAST_HOUR = 9          # a short balance ahead is checked for each morning, space time
FORECAST_WARN_DAYS = 14    # and said only when it's this close


def forecast_alerts(db: sqlite3.Connection, at: float, space_id: str | None = None) -> list[NewEntry]:
    """The space's shared checking could run short before the next payday (forecast.py): once per
    shortfall date, to the space, with what's coming. Built from database values."""
    out: list[NewEntry] = []
    only, args = _only(space_id, "id")
    for sp in db.execute("SELECT id, timezone FROM spaces WHERE kind = 'standard'" + only, args).fetchall():
        local = datetime.fromtimestamp(at, ZoneInfo(sp["timezone"]))
        if local.hour != FORECAST_HOUR and space_id is None:
            continue
        aud = Audience(sp["id"])
        if piggy_banks.first_month(db, sp["id"]) == local.strftime("%Y-%m"):  # the first month: no alarms
            continue
        f = forecast.forecast(db, scope_for(db, aud), local.date())
        if f is None or f["short"] is None or f["short"]["date"] > (local.date() + timedelta(days=FORECAST_WARN_DAYS)).isoformat():
            continue
        cur, short = f["currency"], f["short"]
        coming = [e for e in f["events"] if e["amount_minor"] < 0 and e["date"] <= short["date"]][:3]
        text = (f"Heads up: {goals._and(f['accounts'])} could run about {fmt_money(short['minor'], cur)} short around "
                f"{goals.short_date(short['date'])}"
                + (f", before the {goals.short_date(f['next_payday'])} paycheck" if f["next_payday"] else "") + ". "
                + ("Coming up: " + ", ".join(f"{e['label']} {fmt_money(-e['amount_minor'], cur)} "
                                             f"({goals.short_date(e['date'])})" for e in coming) + ". " if coming else "")
                + "It's an estimate from your usual paychecks, bills and spending.")
        with transaction(db):
            # Once per pay period (the estimate moves a little from day to day).
            if not _claim(db, sp["id"], f"forecast:short:{f['next_payday'] or short['date']}"):
                continue
            eid = conversation.add_log_entry(db, aud, kind="alert", label="forecast_short", author_kind="system",
                                             text=text, payload={"account_ids": f["account_ids"]})
        out.append(NewEntry(eid, sp["id"], aud, "Money could run short"))
    return out


def reconnect_alerts(db: sqlite3.Connection, at: float) -> list[NewEntry]:
    out: list[NewEntry] = []
    with transaction(db):  # re-arm: a healthy connection can be nudged again next time
        db.execute("DELETE FROM alerts_sent WHERE key LIKE 'reconnect:%' AND substr(key, 11) IN "
                   "(SELECT id FROM connections WHERE status = 'ok')")
    for c in db.execute("SELECT * FROM connections WHERE status = 'reauth_required'").fetchall():
        aud = Audience(c["space_id"], c["owner_user_id"])
        with transaction(db):
            if not _claim(db, c["space_id"], f"reconnect:{c['id']}"):
                continue
            text = (f"Sign in to **{c['institution_name']}** again so Piglet can keep up with new "
                    "transactions. It's under Settings, Reconnect.")
            eid = conversation.add_log_entry(db, aud, kind="alert", label="reconnect", author_kind="system",
                                             text=text, payload={"connection_id": c["id"]})
        out.append(NewEntry(eid, c["space_id"], aud, f"Reconnect {c['institution_name']}"))
    return out


def weekly_due(db: sqlite3.Connection, at: float) -> list[tuple[str, str]]:
    """Spaces whose weekly summary is due now: (space_id, key). Doesn't claim."""
    due = []
    for sp in db.execute("SELECT s.id, s.timezone FROM spaces s WHERE EXISTS (SELECT 1 FROM connections c "
                         "WHERE c.space_id = s.id AND c.status != 'disconnected')").fetchall():
        local = datetime.fromtimestamp(at, ZoneInfo(sp["timezone"]))
        if local.weekday() != WEEKLY_WEEKDAY or not WEEKLY_HOUR <= local.hour < WEEKLY_HOUR + WEEKLY_WINDOW_HOURS:
            continue
        key = f"weekly:{local.date().isoformat()}"
        if db.execute("SELECT 1 FROM alerts_sent WHERE space_id = ? AND key = ?", (sp["id"], key)).fetchone() is None:
            due.append((sp["id"], key))
    return due


def automations_due(db: sqlite3.Connection, at: float) -> list[tuple[dict[str, Any], str, str]]:
    """(automation, run key, period hint) for each automation due now and not run yet."""
    out = []
    for r in db.execute("SELECT a.*, s.timezone FROM automations a JOIN spaces s ON s.id = a.space_id "
                        "WHERE a.removed_at IS NULL").fetchall():
        local = datetime.fromtimestamp(at, ZoneInfo(r["timezone"]))
        key = automations.due(r, local)
        if key and db.execute("SELECT 1 FROM alerts_sent WHERE space_id = ? AND key = ?",
                              (r["space_id"], key)).fetchone() is None:
            out.append((dict(r), key, automations.period_hint(r, local.date())))
    return out


def scan(db: sqlite3.Connection, at: float) -> list[NewEntry]:
    """Run every deterministic job; one job failing never stops the others."""
    out: list[NewEntry] = []
    for job in (reconnect_alerts, budget_alerts, goal_leftovers, monthly_recaps, sort_questions, canceled_sorts,
                large_charge_alerts, recurring_alerts, charged_after_cancel, goal_alerts, forecast_alerts):
        try:
            out += job(db, at)
        except Exception as e:
            log_event(logger, logging.ERROR, "proactive_job_error", job=job.__name__, exc=type(e).__name__)
    return out


# ---------------------------------------------------------------- runner --

class Proactive:
    def __init__(self, db_path: str | Path, hub: Hub, *, push: WebPush | None = None,
                 agent: Agent | None = None, clock: Callable[[], float] = time.time) -> None:
        self._db_path = db_path
        self._hub = hub
        self._push = push
        self._agent = agent
        self._clock = clock
        self._swept = 0.0
        self._weekly_tries: dict[str, int] = {}

    async def run(self) -> None:
        log_event(logger, logging.INFO, "proactive_started", push=self._push is not None,
                  weekly=self._agent is not None)
        while True:
            await asyncio.sleep(TICK_SECONDS - self._clock() % TICK_SECONDS)
            try:
                await self.tick()
            except Exception as e:
                log_event(logger, logging.ERROR, "proactive_tick_error", exc=type(e).__name__)

    async def tick(self) -> None:
        at = self._clock()
        if at - self._swept >= SWEEP_SECONDS:
            self._swept = at
            await anyio.to_thread.run_sync(self._with_db, retention.sweep, at)
        entries = await anyio.to_thread.run_sync(self._with_db, scan, at)
        if self._agent is not None:
            for auto, key, hint in await anyio.to_thread.run_sync(self._with_db, automations_due, at):
                entry = await self._automation(auto, key, hint)
                if entry is not None:
                    entries.append(entry)
            for space_id, key in await anyio.to_thread.run_sync(self._with_db, weekly_due, at):
                entry = await self._weekly(space_id, key)
                if entry is not None:
                    entries.append(entry)
        for e in entries:
            await self.deliver(e)

    def _with_db(self, fn: Callable[..., Any], *args: Any) -> Any:
        db = connect(self._db_path)
        try:
            return fn(db, *args)
        finally:
            db.close()

    async def _weekly(self, space_id: str, key: str) -> NewEntry | None:
        """Claim, write with the agent, and release the claim for a retry if nothing was written."""
        def claim(db: sqlite3.Connection) -> bool:
            with transaction(db):
                return _claim(db, space_id, key)
        if not await anyio.to_thread.run_sync(self._with_db, claim):
            return None
        aud = Audience(space_id)
        req = TurnRequest(thread_id=None, requester_id=None, trigger_message_id=None,
                          instruction=WEEKLY_PROMPT, log_audience=aud, log_label="weekly")
        entry_id = None
        try:
            with anyio.fail_after(TURN_TIMEOUT):
                result = await self._agent.run(req, lambda _e: None)  # type: ignore[union-attr]
            entry_id = result.get("message_id")
        except Exception as e:
            log_event(logger, logging.WARNING, "weekly_failed", space_id=space_id, exc=type(e).__name__)
        if entry_id is None:
            tries = self._weekly_tries[f"{space_id}:{key}"] = self._weekly_tries.get(f"{space_id}:{key}", 0) + 1
            if tries < WEEKLY_TRIES:
                def release(db: sqlite3.Connection) -> None:
                    with transaction(db):
                        db.execute("DELETE FROM alerts_sent WHERE space_id = ? AND key = ?", (space_id, key))
                await anyio.to_thread.run_sync(self._with_db, release)
            return None
        log_event(logger, logging.INFO, "weekly_written", space_id=space_id)
        return NewEntry(entry_id, space_id, aud, "Weekly summary")

    async def _automation(self, auto: dict[str, Any], key: str, hint: str) -> NewEntry | None:
        """Claim the run, then write it with the agent (read-only, for the automation's audience)."""
        def claim(db: sqlite3.Connection) -> bool:
            with transaction(db):
                return _claim(db, auto["space_id"], key)
        if not await anyio.to_thread.run_sync(self._with_db, claim):
            return None
        aud = Audience(auto["space_id"], auto["audience_user_id"] if auto["audience"] == "private" else None)
        instruction = (f"Scheduled automation “{auto['title']}”, which a member set up: {auto['instruction']}\n{hint}\n"
                       "Look everything up with tools first. Write a short log entry: one bold line that stands "
                       "on its own as a phone notification, then a few short bullets at most. Under 100 words. You "
                       "may show one chart or table if it helps. No greeting and no sign-off.")
        req = TurnRequest(thread_id=None, requester_id=None, trigger_message_id=None, instruction=instruction,
                          log_audience=aud, log_label="automation",
                          log_payload={"automation_id": auto["id"], "title": auto["title"]})
        try:
            with anyio.fail_after(TURN_TIMEOUT):
                result = await self._agent.run(req, lambda _e: None)  # type: ignore[union-attr]
        except Exception as e:
            log_event(logger, logging.WARNING, "automation_failed", automation_id=auto["id"], exc=type(e).__name__)
            return None
        entry_id = result.get("message_id")
        if entry_id is None:
            return None
        log_event(logger, logging.INFO, "automation_ran", automation_id=auto["id"])
        return NewEntry(entry_id, auto["space_id"], aud, auto["title"])

    async def deliver(self, e: NewEntry) -> None:
        """Live update for anyone in the app, then a push to each person the entry is for."""
        row = await anyio.to_thread.run_sync(
            self._with_db, lambda db: db.execute("SELECT * FROM log_entries WHERE id = ?", (e.entry_id,)).fetchone())
        if row is None:
            return
        self._hub.publish(e.audience, {"type": "log", "entry": entry_view(row)})
        if self._push is not None and e.push:
            await anyio.to_thread.run_sync(self._with_db, self._send_push, e, e.push_text or row["text"])

    def _send_push(self, db: sqlite3.Connection, e: NewEntry, text: str) -> None:
        space = db.execute("SELECT name FROM spaces WHERE id = ?", (e.space_id,)).fetchone()
        if space is None:
            return
        if e.audience.is_shared:
            users = [r["user_id"] for r in db.execute("SELECT user_id FROM memberships WHERE space_id = ?",
                                                       (e.space_id,))]
        else:
            users = [e.audience.user_id]
        for uid in users:
            n_spaces = db.execute("SELECT count(*) FROM memberships WHERE user_id = ?", (uid,)).fetchone()[0]
            if is_stand_in(db, uid):  # a demo's pretend partner has no devices
                continue
            title = e.title + (f" · {space['name']}" if n_spaces > 1 else "")
            try:
                self._push.send(db, uid, title, push_preview(text), url=f"/app/?space={e.space_id}&view=log{e.url_query}")  # type: ignore[union-attr]
            except Exception as ex:  # the entry is already in the log
                log_event(logger, logging.WARNING, "proactive_push_failed", user_id=uid, exc=type(ex).__name__)
