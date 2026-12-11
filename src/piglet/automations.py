"""Automations: something Piglet writes to the log on a schedule.

"Every Friday at 6 PM, tell us what we spent eating out this week" becomes an automation: a
title, the instruction Piglet follows, and a schedule (daily, weekly on a weekday, or monthly on
a day) at an hour in the space's time zone. Members create and remove them by accepting
proposals (``proposals.py``), like any change to the space. Each run is a read-only log turn
(``proactive.py``) for the audience of the conversation it was made in, so one made in a private
conversation stays private, and it can only read what that audience can see.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from .db import now, transaction
from .ids import check_id, new_id
from .scope import Audience
from .spaces import audit, require_member

CADENCES = ("daily", "weekly", "monthly")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TITLE_MAX = 60
INSTRUCTION_MAX = 600
MAX_PER_SPACE = 10
RUN_WINDOW_HOURS = 3  # a run missed by more than this (server down) waits for the next one


class AutomationError(ValueError):
    """A change that can't be made. The message is safe to show."""


@dataclass(frozen=True)
class Spec:
    title: str
    instruction: str
    cadence: str
    weekday: int | None
    day_of_month: int | None
    hour: int


def clean(raw: dict[str, Any]) -> Spec:
    title = " ".join(str(raw.get("title") or "").split())
    instruction = " ".join(str(raw.get("instruction") or "").split())
    if not 0 < len(title) <= TITLE_MAX:
        raise AutomationError(f"title must be 1-{TITLE_MAX} characters")
    if not 0 < len(instruction) <= INSTRUCTION_MAX:
        raise AutomationError(f"instruction must be 1-{INSTRUCTION_MAX} characters")
    cadence = raw.get("cadence")
    if cadence not in CADENCES:
        raise AutomationError("cadence must be daily, weekly or monthly")
    hour = raw.get("hour")
    if not isinstance(hour, int) or not 0 <= hour <= 23:
        raise AutomationError("hour must be 0-23")
    weekday = day = None
    if cadence == "weekly":
        weekday = raw.get("weekday")
        if weekday not in WEEKDAYS:
            raise AutomationError("weekday must be a day name, e.g. Friday")
        weekday = WEEKDAYS.index(weekday)
    if cadence == "monthly":
        day = raw.get("day_of_month")
        if not isinstance(day, int) or not 1 <= day <= 28:
            raise AutomationError("day_of_month must be 1-28")
    return Spec(title, instruction, cadence, weekday, day, hour)


def when(spec: Spec | sqlite3.Row) -> str:
    """'Every Friday at 6 PM', from validated values."""
    get = (lambda k: spec[k]) if isinstance(spec, sqlite3.Row) else (lambda k: getattr(spec, k))
    hour = get("hour")
    at = f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"
    if get("cadence") == "daily":
        return f"Every day at {at}"
    if get("cadence") == "weekly":
        return f"Every {WEEKDAYS[get('weekday')]} at {at}"
    d = get("day_of_month")
    suffix = "th" if 11 <= d <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")
    return f"On the {d}{suffix} of every month at {at}"


def describe(spec: Spec, audience: Audience) -> str:
    who = "for everyone in the space" if audience.is_shared else "just for you"
    return f"{when(spec)}, Piglet posts “{spec.title}” in the log, {who}: {spec.instruction}"


def create(db: sqlite3.Connection, audience: Audience, actor_id: str, spec: Spec) -> str:
    require_member(db, audience.space_id, actor_id)
    active = db.execute("SELECT count(*) FROM automations WHERE space_id = ? AND removed_at IS NULL",
                        (audience.space_id,)).fetchone()[0]
    if active >= MAX_PER_SPACE:
        raise AutomationError(f"a space can have at most {MAX_PER_SPACE} automations")
    aid = new_id("auto")
    with transaction(db):
        db.execute("INSERT INTO automations (id, space_id, audience, audience_user_id, title, instruction, cadence, "
                   "weekday, day_of_month, hour, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (aid, audience.space_id, "shared" if audience.is_shared else "private", audience.user_id,
                    spec.title, spec.instruction, spec.cadence, spec.weekday, spec.day_of_month, spec.hour,
                    actor_id, now()))
        audit(db, audience.space_id, actor_id, "automation_created", automation_id=aid)
    return aid


def visible(db: sqlite3.Connection, audience: Audience) -> list[sqlite3.Row]:
    """Active automations this audience can see: shared ones, plus the person's own private ones."""
    return db.execute("SELECT * FROM automations WHERE space_id = ? AND removed_at IS NULL "
                      "AND (audience = 'shared' OR audience_user_id = ?) ORDER BY created_at",
                      (audience.space_id, audience.user_id or "")).fetchall()


def get(db: sqlite3.Connection, audience: Audience, automation_id: Any) -> sqlite3.Row:
    try:
        aid = check_id(automation_id, "auto")
    except ValueError:
        raise AutomationError("automation_id must be an id from the automations tool") from None
    row = next((r for r in visible(db, audience) if r["id"] == aid), None)
    if row is None:
        raise AutomationError("automation not found")
    return row


def remove(db: sqlite3.Connection, audience: Audience, actor_id: str, automation_id: str) -> None:
    require_member(db, audience.space_id, actor_id)
    row = get(db, audience, automation_id)
    with transaction(db):
        db.execute("UPDATE automations SET removed_at = ? WHERE id = ?", (now(), row["id"]))
        audit(db, audience.space_id, actor_id, "automation_removed", automation_id=row["id"])


def due(row: sqlite3.Row, local: datetime) -> str | None:
    """The run key if this automation should run now (``local``: the space's time), else None.
    The key names the run's day, so each run happens at most once (``alerts_sent``)."""
    today = local.date()
    if row["cadence"] == "weekly" and today.weekday() != row["weekday"]:
        return None
    if row["cadence"] == "monthly" and today.day != row["day_of_month"]:
        return None
    start = datetime.combine(today, datetime.min.time(), local.tzinfo).replace(hour=row["hour"])
    if not start <= local < start + timedelta(hours=RUN_WINDOW_HOURS):
        return None
    return f"auto:{row['id']}:{today.isoformat()}"


def audience_of(row: sqlite3.Row) -> Audience:
    return Audience(row["space_id"], row["audience_user_id"] if row["audience"] == "private" else None)


def period_hint(row: sqlite3.Row, today: date) -> str:
    """What 'this period' means for a run, so the instruction's 'this week' has dates."""
    if row["cadence"] == "daily":
        return f"Today is {today.isoformat()}."
    if row["cadence"] == "weekly":
        return f"Today is {today.isoformat()}; the last 7 days are {(today - timedelta(days=6)).isoformat()} to today."
    return f"Today is {today.isoformat()}; this month began {today.replace(day=1).isoformat()}."
