"""How each person views the piggy banks: by month, by week, or by pay period.

The budget is shared and stays monthly (piggy_banks.py); a **view** (a "lens") changes only how
one person's app shows it. Alex can see Groceries by week while Sam sees it by month, and nothing
changes for Sam. Views are per person and per piggy bank (``piggy_bank_views``), with a per-person
default (``piggy_bank_id = ''``) for piggy banks without their own; with neither, it's ``month``.
The pay period lens uses that person's pay schedule (``pay_schedules``, per person, since paydays
don't depend on the space). Members change their own views only by accepting Piglet's
``my_view`` proposal, which belongs to the person who asked (proposals.py); alerts stay monthly.

**Order** is personal too (``piggy_bank_order``): someone who drags their pigs around on home
changes only their own home (goals they see included). ``piggy_banks.position`` stays the space's order, which proposals
change, and is what everyone else (and Piglet's lists) sees. The rule (``in_order``): the piggy
banks you've placed come first, in your order; any you haven't (new since you last arranged
them) follow in the space's order. Saving (``save_order``) places exactly the ones you send.

**The math** (for the current month; any other month shows by month). ``today`` is the date in the
space's time zone.

* The window is this week (Monday to Sunday) or this pay period (from the last payday on or
  before today up to the day before the next one), clipped to the month: a week that starts in
  September and ends in October is, in October, the October days of it.
* ``available`` is the month's amount plus moves plus what rolled over (as in ``status``).
  ``before`` is what the piggy bank counted from the 1st to the day before the window, and
  ``through`` from the 1st to the window's last day, each floored at zero like the month's
  spending (refunds refill, never past full). Spent in the window = ``through - before``.
* Left at the start of the window = ``available - before``. The window's share =
  ``max(0, left at start) × days of the window ÷ days left in the month from the window's start``,
  rounded down to a minor unit. Left = share - spent in the window (negative = over).
* So the shares always add up to the real monthly budget: the last window of the month has every
  remaining day, so its share is everything left. Overspent before the window (or nothing left)
  means a share of zero. A move counts for the whole month, so it changes the share of the
  window it's made in onward. Piggy banks exist for whole months (they start and stop by month),
  so one that starts this month has its full amount from the 1st.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import piggy_banks, queries
from .db import now, transaction
from .ids import check_id
from .scope import Scope
from .spaces import require_member

LENSES = ("month", "week", "pay_period")
VIEWS = ("month", "week", "mine")  # what the app asks for: everything by month, everything by week, or yours
CADENCES = ("weekly", "biweekly", "semimonthly", "monthly")
DEFAULT = ""  # piggy_bank_views.piggy_bank_id for a person's default
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LENS_PHRASE = {"month": "by month", "week": "by week", "pay_period": "by pay period"}


class ViewError(ValueError):
    """A view change that can't be made. The message is safe to show."""


@dataclass(frozen=True)
class PaySchedule:
    cadence: str
    anchor: date            # one payday
    second_day: int | None  # semimonthly: the other day of the month

    @classmethod
    def of_row(cls, row: sqlite3.Row | dict[str, Any]) -> PaySchedule:
        return cls(row["cadence"], date.fromisoformat(row["anchor"]), row["second_day"])

    def as_dict(self) -> dict[str, Any]:
        return {"cadence": self.cadence, "anchor": self.anchor.isoformat(), "second_day": self.second_day}


@dataclass(frozen=True)
class Window:
    lens: str
    start: date
    end: date               # inclusive, within the month
    next_payday: date | None = None


# ------------------------------------------------------------------- dates --

def space_today(db: sqlite3.Connection, space_id: str) -> date:
    tz = db.execute("SELECT timezone FROM spaces WHERE id = ?", (space_id,)).fetchone()["timezone"]
    return datetime.now(ZoneInfo(tz)).date()


def _month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _day_in(year: int, month: int, day: int) -> date:
    """``day`` of that month, or its last day when the month is shorter."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _add_months(d: date, n: int) -> tuple[int, int]:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return y, m + 1


def paydays(schedule: PaySchedule, today: date) -> tuple[date, date]:
    """(the last payday on or before ``today``, the next one after it)."""
    c = schedule.cadence
    if c in ("weekly", "biweekly"):
        step = 7 if c == "weekly" else 14
        k = (today - schedule.anchor).days // step  # floor, so an anchor in the future works too
        last = schedule.anchor + timedelta(days=k * step)
        return last, last + timedelta(days=step)
    days = [schedule.anchor.day] + ([schedule.second_day] if c == "semimonthly" and schedule.second_day else [])
    candidates = sorted({_day_in(*_add_months(today, n), d) for n in (-1, 0, 1) for d in days})
    last = max(x for x in candidates if x <= today)
    return last, min(x for x in candidates if x > today)


def window(lens: str, today: date, schedule: PaySchedule | None = None) -> Window:
    """This week, pay period or month around ``today``, clipped to today's month."""
    first, last = today.replace(day=1), _month_end(today)
    if lens == "week":
        monday = today - timedelta(days=today.weekday())
        return Window(lens, max(monday, first), min(monday + timedelta(days=6), last))
    if lens == "pay_period":
        if schedule is None:
            raise ViewError("the pay period view needs a pay schedule")
        paid, nxt = paydays(schedule, today)
        return Window(lens, max(paid, first), min(nxt - timedelta(days=1), last), nxt)
    return Window("month", first, last)


def share(available: int, before: int, through: int, w: Window) -> dict[str, int]:
    """The window's share of what's left, what it spent and what's left of it (module docstring).
    ``before``/``through``: the piggy bank's spending from the 1st to the day before the window /
    to its last day, not yet floored."""
    before, through = max(0, before), max(0, through)
    days = (w.end - w.start).days + 1
    days_left = (_month_end(w.start) - w.start).days + 1
    at_start = max(0, available - before)
    s = at_start * days // days_left
    spent = through - before
    return {"share_minor": s, "spent_minor": spent, "left_minor": s - spent}


# ------------------------------------------------------------- reading --

def saved_views(db: sqlite3.Connection, space_id: str, user_id: str) -> dict[str, str]:
    """This person's views here: piggy bank id (or '' for their default) -> lens."""
    return {r["piggy_bank_id"]: r["lens"] for r in db.execute(
        "SELECT piggy_bank_id, lens FROM piggy_bank_views WHERE space_id = ? AND user_id = ?", (space_id, user_id))}


def pay_schedule(db: sqlite3.Connection, user_id: str) -> PaySchedule | None:
    row = db.execute("SELECT * FROM pay_schedules WHERE user_id = ?", (user_id,)).fetchone()
    return PaySchedule.of_row(row) if row else None


def saved_order(db: sqlite3.Connection, space_id: str, user_id: str) -> list[str]:
    """The piggy bank ids this person has placed here, in their order."""
    return [r["piggy_bank_id"] for r in db.execute(
        "SELECT piggy_bank_id FROM piggy_bank_order WHERE space_id = ? AND user_id = ? ORDER BY position",
        (space_id, user_id))]


def in_order(db: sqlite3.Connection, space_id: str, user_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` (in the space's order) as ``user_id`` keeps them: the ones they've placed first, in
    their order, then the rest in the space's order. Only this person's order is read."""
    mine = {pid: i for i, pid in enumerate(saved_order(db, space_id, user_id))}
    placed = sorted((r for r in rows if r["id"] in mine), key=lambda r: mine[r["id"]])
    return placed + [r for r in rows if r["id"] not in mine]


def save_order(db: sqlite3.Connection, space_id: str, user_id: str, ids: Any, month: str) -> list[str]:
    """Set ``user_id``'s own order of the piggy banks here to ``ids``: piggy banks of this space
    that exist in ``month`` (this month), each once. Ones left out become unplaced (they follow
    in the space's order). Nobody else's order changes."""
    require_member(db, space_id, user_id)
    if not isinstance(ids, list) or not ids or len(ids) > 200:
        raise ViewError("ids must be a list of piggy bank ids")
    ids = [check_id(i, "pig") for i in ids]
    if len(set(ids)) != len(ids):
        raise ViewError("each piggy bank can appear only once")
    # The space's piggy banks, and the goals this person sees on their home (goals.py): never
    # another person's private goal, which would otherwise say it exists.
    from . import goals
    from .scope import Audience, scope_for
    live = {r["id"] for r in db.execute("SELECT id FROM piggy_banks WHERE space_id = ? AND kind = 'spend' "
                                        "AND (removed_from IS NULL OR removed_from > ?)", (space_id, month))}
    live |= {r["id"] for r in goals.rows(db, scope_for(db, Audience(space_id, user_id)), month)}
    if any(i not in live for i in ids):
        raise ViewError("unknown piggy bank")
    t = now()
    with transaction(db):
        db.execute("DELETE FROM piggy_bank_order WHERE space_id = ? AND user_id = ?", (space_id, user_id))
        db.executemany("INSERT INTO piggy_bank_order (space_id, user_id, piggy_bank_id, position, updated_at) "
                       "VALUES (?, ?, ?, ?, ?)", [(space_id, user_id, pid, i, t) for i, pid in enumerate(ids)])
    return ids


def lens_for(views: dict[str, str], piggy_bank_id: str) -> str:
    return views.get(piggy_bank_id) or views.get(DEFAULT) or "month"


def apply(db: sqlite3.Connection, scope: Scope, user_id: str, st: dict[str, Any], view: str,
          today: date) -> dict[str, Any]:
    """``piggy_banks.status`` output as ``user_id`` views it: ``month`` (everything by month),
    ``week`` (everything by week) or ``mine`` (their saved views). Rows with a week or pay period
    lens get a ``view`` with the window, its share, spent and left; the result gets ``view``: what
    was asked, whether this person has saved views, and the lens (one lens, or ``mixed``). Only
    this person's own views and pay schedule are read (``user_id`` is the session's)."""
    if view not in VIEWS:
        raise ViewError("view must be month, week or mine")
    require_member(db, scope.space_id, user_id)
    saved = saved_views(db, scope.space_id, user_id)
    schedule = pay_schedule(db, user_id)
    current = st["month"] == today.strftime("%Y-%m")
    missing = False
    lenses: dict[str, str] = {}
    for r in st["piggy_banks"]:
        lens = "month" if not current or view == "month" else "week" if view == "week" else lens_for(saved, r["id"])
        if lens == "pay_period" and schedule is None:
            lens, missing = "month", True
        lenses[r["id"]] = lens
    windows = {lens: window(lens, today, schedule) for lens in set(lenses.values())}
    spent: dict[str, tuple[dict[str, int], dict[str, int]]] = {}
    for lens, w in windows.items():
        if lens == "month":
            continue
        month = st["month"]
        before = (piggy_banks.spent_between(db, scope, month, w.start.replace(day=1).isoformat(),
                                            (w.start - timedelta(days=1)).isoformat())
                  if w.start.day > 1 else {})
        through = piggy_banks.spent_between(db, scope, month, w.start.replace(day=1).isoformat(), w.end.isoformat())
        spent[lens] = (before, through)
    rows = []
    for r in st["piggy_banks"]:
        lens = lenses[r["id"]]
        row = dict(r)
        if lens != "month":
            w = windows[lens]
            before, through = spent[lens]
            row["view"] = {"lens": lens, **_window_view(w, today),
                           **share(r["available_minor"], before.get(r["id"], 0), through.get(r["id"], 0), w)}
        else:
            row["view"] = None
        rows.append(row)
    distinct = set(lenses.values())
    if not distinct:  # no piggy banks this month: what they'd see
        distinct = {"month" if view == "month" or not current else "week" if view == "week"
                    else lens_for(saved, DEFAULT)}
    lens = next(iter(distinct)) if len(distinct) == 1 else "mixed"
    if lens == "pay_period" and schedule is None:
        lens, missing = "month", True
    top: dict[str, Any] = {"requested": view, "saved": bool(saved), "lens": lens, "today": today.isoformat(),
                           "needs_pay_schedule": missing}
    if lens in ("week", "pay_period") and lens in windows:
        top.update(_window_view(windows[lens], today))
    return {**st, "piggy_banks": rows, "view": top}


def _window_view(w: Window, today: date) -> dict[str, Any]:
    return {"start": w.start.isoformat(), "end": w.end.isoformat(),
            "days_left": (w.end - today).days + 1,
            "next_payday": w.next_payday.isoformat() if w.next_payday else None}


# ------------------------------------------------------------ paydays --

INCOME_LOOKBACK_DAYS = 120
_DIGITS = re.compile(r"[\d#*]+")


def detect_paydays(db: sqlite3.Connection, scope: Scope, today: date) -> list[dict[str, Any]]:
    """Regular deposits in income categories on the accounts this scope can see (a paycheck on a
    private account shows only in that person's private conversations): each source with at least
    three deposits in the last ~4 months on a weekly, every-other-week, twice-a-month or monthly
    pattern, and the pay schedule it suggests. A suggestion only; the person confirms."""
    rows = queries.income_deposits(db, scope, date_from=(today - timedelta(days=INCOME_LOOKBACK_DAYS)).isoformat())
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        key = " ".join(_DIGITS.sub(" ", (r["source"] or "").lower()).split())[:60]
        if key:
            groups.setdefault(key, []).append(r)
    out = []
    for deposits in groups.values():
        dates = sorted({date.fromisoformat(r["date"]) for r in deposits})
        if len(dates) < 3:
            continue
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        med = statistics.median(gaps)
        days = sorted({d.day for d in dates})
        schedule: PaySchedule | None = None
        if 6 <= med <= 8 and all(5 <= g <= 9 for g in gaps):
            schedule = PaySchedule("weekly", dates[-1], None)
        elif 13 <= med <= 15 and all(13 <= g <= 15 for g in gaps) and len(days) > 2:
            schedule = PaySchedule("biweekly", dates[-1], None)
        elif 12 <= med <= 18 and all(10 <= g <= 20 for g in gaps):
            pair = _two_days(dates)
            if pair:
                schedule = PaySchedule("semimonthly", _day_in(dates[-1].year, dates[-1].month, pair[0]), pair[1])
        elif 26 <= med <= 35 and all(25 <= g <= 36 for g in gaps):
            schedule = PaySchedule("monthly", dates[-1], None)
        if schedule is None:
            continue
        _, nxt = paydays(schedule, today)
        amounts = [r["amount_minor"] for r in deposits]
        out.append({"source": clean_source(deposits[-1]["source"]), "key": source_key(deposits[-1]["source"]),
                    "deposits": len(dates), "first_deposit": dates[0].isoformat(), "last_deposit": dates[-1].isoformat(),
                    "typical_amount_minor": int(statistics.median(amounts)), "currency": deposits[-1]["currency"],
                    "suggested_schedule": schedule.as_dict(), "described": describe_schedule(schedule),
                    "next_payday": nxt.isoformat(), "_dates": set(dates)})
    # A source that's stopped (nothing for well over a pay period) isn't coming: a job that ended, or
    # a paycheck now under a different name.
    out = [p for p in out if (today - date.fromisoformat(p["last_deposit"])).days <= STOPPED_DAYS[p["suggested_schedule"]["cadence"]]]
    # One paycheck whose bank description changed ("WRITER PAYROLL" then "WRITER INC PAYROLL") shows
    # up as two sources: the same schedule and amount, never on the same day. Keep the newer one.
    kept: list[dict[str, Any]] = []
    for p in sorted(out, key=lambda x: x["last_deposit"], reverse=True):
        same = next((k for k in kept if _same_paycheck(k, p)), None)
        if same is None:
            kept.append(p)
        else:
            same["deposits"] += p["deposits"]
            same["first_deposit"] = min(same["first_deposit"], p["first_deposit"])
            same["_dates"] |= p["_dates"]
    for k in kept:
        del k["_dates"]
    return sorted(kept, key=lambda x: -x["deposits"])


def _same_paycheck(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Same cadence, paydays within a few days of each other (a weekend payday comes early, which
    can move a detected day), amounts within 10%, and never paid on the same day."""
    sa, sb = a["suggested_schedule"], b["suggested_schedule"]
    if sa["cadence"] != sb["cadence"]:
        return False
    def days(s: dict[str, Any]) -> list[int]:
        d = date.fromisoformat(s["anchor"])
        if s["cadence"] in ("weekly", "biweekly"):
            return [d.weekday()]
        return sorted({d.day, s["second_day"]} - {None}) if s["cadence"] == "semimonthly" else [d.day]
    da, db_ = days(sa), days(sb)
    close = len(da) == len(db_) and all(abs(x - y) <= PAYDAY_DRIFT for x, y in zip(da, db_))
    near = abs(a["typical_amount_minor"] - b["typical_amount_minor"]) <= max(a["typical_amount_minor"], b["typical_amount_minor"]) // 10
    return close and near and not (a["_dates"] & b["_dates"])


PAYDAY_DRIFT = 3  # days a detected payday can move (a weekend payday comes early)
STOPPED_DAYS = {"weekly": 17, "biweekly": 31, "semimonthly": 35, "monthly": 50}  # no deposit for longer: stopped
_NOISE = re.compile(r"\b(?:PPD|CCD|WEB|ACH|DES|INDN|CO ENTRY|ORIG CO NAME|ID|TRN|ENTRY DESCR)\b:?.*$", re.I)


def clean_source(source: str | None) -> str:
    """"WRITER INC PAYROLL PPD ID: 9117571000" -> "Writer Inc Payroll": the bank's codes dropped,
    and shouting turned into a name."""
    s = (source or "").strip()
    if s.upper().startswith("ORIG CO NAME:"):
        s = s[len("ORIG CO NAME:"):]
    s = _NOISE.sub("", s).strip(" -:*") or (source or "").strip()
    return s.title() if s.isupper() else s


def source_key(source: str | None) -> str:
    """A paycheck source's lasting key: its cleaned name, lowercased, without digits."""
    return " ".join(_DIGITS.sub(" ", clean_source(source).lower()).split())[:60]


def _two_days(dates: list[date]) -> tuple[int, int] | None:
    """Twice a month: the two days of the month the deposits cluster on (each cluster within 3
    days, for weekends and holidays), earliest first; None if they don't. A cluster at the month's
    end (28th or later) is the 31st, which means the last day."""
    days = sorted({d.day for d in dates})
    if len(days) < 2:
        return None
    cut = max(range(1, len(days)), key=lambda i: days[i] - days[i - 1])
    early, late = days[:cut], days[cut:]
    if early[-1] - early[0] > 3 or late[-1] - late[0] > 3:
        return None
    return early[0], (31 if late[-1] >= 28 else late[0])


def describe_schedule(s: PaySchedule) -> str:
    """'every other Friday from Oct 24', 'the 1st and 15th of each month', ..."""
    wd = WEEKDAYS[s.anchor.weekday()]
    since = f"{s.anchor:%b} {s.anchor.day}"
    if s.cadence == "weekly":
        return f"every {wd} from {since}"
    if s.cadence == "biweekly":
        return f"every other {wd} from {since}"
    if s.cadence == "semimonthly":
        a, b = sorted((s.anchor.day, s.second_day or 0))
        return f"the {_nth(a)} and {_nth(b)} of each month"
    return f"the {_nth(s.anchor.day)} of each month"


def _nth(day: int) -> str:
    if day >= 29:
        return f"{day}{'th' if day != 31 else 'st'} (or the month's last day)"
    return f"{day}{'th' if 11 <= day % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')}"


# ------------------------------------------------------------ proposals --

def clean(db: sqlite3.Connection, space_id: str, user_id: str, raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Validate a view change for ``user_id`` (the person who asked): a default lens and/or lenses
    per piggy bank (``default`` clears one back to the person's default), and/or a pay schedule.
    Returns the payload to store; ``describe`` writes its summary."""
    require_member(db, space_id, user_id)
    default = raw.get("default_lens") or None
    if default is not None and default not in LENSES:
        raise ViewError("default_lens must be month, week, pay_period or empty")
    items, seen = [], set()
    for it in raw.get("piggy_banks") or []:
        if not isinstance(it, dict):
            raise ViewError("each piggy bank must be an object")
        lens = it.get("lens")
        if lens not in (*LENSES, "default"):
            raise ViewError("lens must be month, week, pay_period or default")
        try:
            pid = piggy_banks._bank(db, space_id, it.get("piggy_bank_id"))["id"]
        except piggy_banks.PiggyBankError as e:
            raise ViewError(str(e)) from None
        if pid in seen:
            raise ViewError("a piggy bank is listed twice")
        seen.add(pid)
        items.append({"piggy_bank_id": pid, "lens": lens})
    sched = _clean_schedule(raw.get("pay_schedule"), today)
    if default is None and not items and sched is None:
        raise ViewError("change at least one view or the pay schedule")
    after = _after(saved_views(db, space_id, user_id), default, items)
    uses_pay = any(v == "pay_period" for v in after.values())
    if uses_pay and sched is None and pay_schedule(db, user_id) is None:
        raise ViewError("the pay period view needs a pay schedule: ask when they're paid, or suggest one from "
                        "my_view's detected_paydays, and include it")
    return {"default": default, "items": items, "pay_schedule": sched.as_dict() if sched else None}


def _clean_schedule(raw: Any, today: date) -> PaySchedule | None:
    if raw is None or raw == {} or (isinstance(raw, dict) and not raw.get("cadence")):
        return None
    if not isinstance(raw, dict):
        raise ViewError("pay_schedule must be an object or null")
    cadence = raw.get("cadence")
    if cadence not in CADENCES:
        raise ViewError("cadence must be weekly, biweekly, semimonthly or monthly")
    try:
        anchor = date.fromisoformat(str(raw.get("anchor_date") or ""))
    except ValueError:
        raise ViewError("anchor_date must be a payday as YYYY-MM-DD") from None
    if abs((anchor - today).days) > 400:
        raise ViewError("anchor_date must be a payday within about a year of today")
    second = None
    if cadence == "semimonthly":
        second = raw.get("second_day")
        if not isinstance(second, int) or not 1 <= second <= 31 or second == anchor.day:
            raise ViewError("semimonthly needs second_day: the other payday's day of the month (1-31)")
    return PaySchedule(cadence, anchor, second)


def _after(saved: dict[str, str], default: str | None, items: list[dict[str, str]]) -> dict[str, str]:
    out = dict(saved)
    if default is not None:
        out[DEFAULT] = default
    for it in items:
        if it["lens"] == "default":
            out.pop(it["piggy_bank_id"], None)
        else:
            out[it["piggy_bank_id"]] = it["lens"]
    return out


def describe(db: sqlite3.Connection, space_id: str, user_id: str, payload: dict[str, Any], today: date) -> str:
    """The proposal card: the whole view it leaves this person with, from database names, e.g.
    "Your view: Groceries, Eating out by week; everything else by month. Pay schedule: every
    other Friday from Oct 24"."""
    after = _after(saved_views(db, space_id, user_id), payload["default"], payload["items"])
    banks = piggy_banks._active(db, space_id, today.strftime("%Y-%m")) or db.execute(
        "SELECT id, name FROM piggy_banks WHERE space_id = ? AND kind = 'spend' AND removed_from IS NULL "
        "ORDER BY position, id",
        (space_id,)).fetchall()
    default = after.get(DEFAULT) or "month"
    groups: dict[str, list[str]] = {}
    for b in banks:
        lens = after.get(b["id"]) or default
        if lens != default:
            groups.setdefault(lens, []).append(b["name"])
    parts = [f"{', '.join(names)} {LENS_PHRASE[lens]}" for lens, names in
             sorted(groups.items(), key=lambda kv: LENSES.index(kv[0]))]
    parts.append(f"{'everything else' if parts else 'every piggy bank'} {LENS_PHRASE[default]}")
    text = "Your view: " + "; ".join(parts) + "."
    if payload.get("pay_schedule"):
        text += " Pay schedule: " + describe_schedule(PaySchedule.of_row(payload["pay_schedule"])) + "."
    return text


def save(db: sqlite3.Connection, space_id: str, user_id: str, payload: dict[str, Any]) -> None:
    """Apply an accepted view proposal for ``user_id`` (its owner). Piggy banks removed since are
    skipped; nobody else's views change."""
    require_member(db, space_id, user_id)
    t = now()
    with transaction(db):
        upsert = ("INSERT INTO piggy_bank_views (space_id, user_id, piggy_bank_id, lens, updated_at) "
                  "VALUES (?, ?, ?, ?, ?) ON CONFLICT (space_id, user_id, piggy_bank_id) "
                  "DO UPDATE SET lens = excluded.lens, updated_at = excluded.updated_at")
        if payload.get("pay_schedule"):
            s = PaySchedule.of_row(payload["pay_schedule"])
            db.execute("INSERT INTO pay_schedules (user_id, cadence, anchor, second_day, updated_at) "
                       "VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET cadence = excluded.cadence, "
                       "anchor = excluded.anchor, second_day = excluded.second_day, updated_at = excluded.updated_at",
                       (user_id, s.cadence, s.anchor.isoformat(), s.second_day, t))
        if payload.get("default"):
            db.execute(upsert, (space_id, user_id, DEFAULT, payload["default"], t))
        for it in payload.get("items") or []:
            pid = check_id(it["piggy_bank_id"], "pig")
            if db.execute("SELECT 1 FROM piggy_banks WHERE id = ? AND space_id = ? AND removed_from IS NULL",
                          (pid, space_id)).fetchone() is None:
                continue
            if it["lens"] == "default":
                db.execute("DELETE FROM piggy_bank_views WHERE space_id = ? AND user_id = ? AND piggy_bank_id = ?",
                           (space_id, user_id, pid))
            else:
                db.execute(upsert, (space_id, user_id, pid, it["lens"], t))
        uses_pay = db.execute("SELECT 1 FROM piggy_bank_views WHERE space_id = ? AND user_id = ? AND lens = 'pay_period'",
                              (space_id, user_id)).fetchone()
        if uses_pay and pay_schedule(db, user_id) is None:
            raise ViewError("the pay period view needs a pay schedule")


def summary_for_model(db: sqlite3.Connection, space_id: str, user_id: str, scope: Scope,
                      today: date) -> dict[str, Any]:
    """``my_view``: the requester's own views and pay schedule, this week's and pay period's
    windows, and paydays detected on the accounts this conversation can see."""
    saved = saved_views(db, space_id, user_id)
    sched = pay_schedule(db, user_id)
    banks = piggy_banks._active(db, space_id, today.strftime("%Y-%m"))
    out: dict[str, Any] = {
        "today": today.isoformat(),
        "default_lens": saved.get(DEFAULT) or "month",
        "piggy_banks": [{"id": b["id"], "name": b["name"], "lens": lens_for(saved, b["id"]),
                         "own_setting": b["id"] in saved} for b in banks],
        "pay_schedule": ({**sched.as_dict(), "described": describe_schedule(sched)} if sched else None),
        "this_week": _window_dates(window("week", today)),
        "this_pay_period": _window_dates(window("pay_period", today, sched)) if sched else None,
        "detected_paydays": detect_paydays(db, scope, today),
    }
    return out


def _window_dates(w: Window) -> dict[str, Any]:
    return {"start": w.start.isoformat(), "end": w.end.isoformat(),
            **({"next_payday": w.next_payday.isoformat()} if w.next_payday else {})}

