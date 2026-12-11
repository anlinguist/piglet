"""Expected money: what people tell Piglet will change, so the forecast (forecast.py) counts it.

History can't know that Social Security has maxed out for the year, that a W-4 change adds $700 a
month, or that a commission lands in late November. People tell Piglet; Piglet proposes one of these
and a member accepts it (proposals.py), like any change:

* **paycheck**: a detected paycheck (``piggy_views.detect_paydays``, by its ``source_key``) is
  ``amount_minor`` per paycheck from ``starts`` until ``ends`` (open-ended when None). The forecast
  uses it instead of the usual amount on those paydays.
* **one_time**: money on a day: positive in (a commission, a refund), negative out (a tax bill).

Each has an audience, like a memory: made in a shared conversation it's the space's; in a private
one, its person's own. A forecast counts the ones its audience can see (the space's: shared only).
Labels are short and shown as written, like piggy bank names; the proposal card's summary is the
server's. A person's private ones go when they leave (purge.py), all of them with the space.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from .db import now, transaction
from .ids import check_id, new_id
from .piggy_banks import fmt
from .scope import Audience
from .spaces import audit, require_member

KINDS = ("paycheck", "one_time")
LABEL_MAX = 40
MAX_ACTIVE = 30
MAX_AMOUNT = 10 ** 10


class ExpectedError(ValueError):
    """A change that can't be made. The message is safe to show."""


def _visible_sql(audience: Audience) -> tuple[str, list[Any]]:
    return ("space_id = ? AND removed_at IS NULL AND (audience = 'shared' OR audience_user_id = ?)",
            [audience.space_id, audience.user_id or ""])


def active(db: sqlite3.Connection, audience: Audience, today: date) -> list[sqlite3.Row]:
    """What this audience can see that isn't over yet."""
    where, params = _visible_sql(audience)
    return db.execute(f"SELECT * FROM expected_money WHERE {where} AND coalesce(ends, starts, '') >= ? "
                      "ORDER BY starts, id", [*params, today.isoformat()]).fetchall()


def _date(value: Any, what: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ExpectedError(f"{what} must be YYYY-MM-DD") from None


def clean(raw: dict[str, Any], paychecks: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """Validate a new one against the paychecks this conversation's forecast sees (``source`` must be
    one of them for a paycheck change). Checked when proposed and again when accepted."""
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ExpectedError("kind must be paycheck or one_time")
    amount = raw.get("amount_minor")
    if not isinstance(amount, int) or isinstance(amount, bool) or abs(amount) > MAX_AMOUNT or amount == 0:
        raise ExpectedError("amount must be a non-zero number of dollars")
    starts = _date(raw.get("starts"), "date" if kind == "one_time" else "starts")
    ends = _date(raw["ends"], "ends") if raw.get("ends") else None
    if kind == "one_time":
        ends = None
        if starts < today.isoformat():
            raise ExpectedError("the date must be today or later")
        label = " ".join(str(raw.get("label") or "").split())
        if not 0 < len(label) <= LABEL_MAX:
            raise ExpectedError(f"label must be 1-{LABEL_MAX} characters, e.g. Q3 commission")
        key = None
    else:
        if amount <= 0:
            raise ExpectedError("a paycheck's amount must be more than zero")
        want = str(raw.get("source") or "").strip().lower()
        match = next((p for p in paychecks if want and want in (p["source"].lower(), p["key"])), None)
        if match is None:
            names = ", ".join(p["source"] for p in paychecks) or "none detected"
            raise ExpectedError(f"source must be one of the paychecks the forecast sees: {names}")
        label, key = match["source"], match["key"]
        if ends is not None and ends < starts:
            raise ExpectedError("ends must be on or after starts")
    return {"kind": kind, "label": label, "source_key": key, "amount_minor": amount, "starts": starts, "ends": ends}


def describe(spec: dict[str, Any], currency: str, shared: bool) -> str:
    """"Expect Writer Inc Payroll to be $6,950 a paycheck from Nov 13 through Dec 31, 2026." """
    d = lambda iso: f"{date.fromisoformat(iso):%b} {date.fromisoformat(iso).day}, {date.fromisoformat(iso).year}"  # noqa: E731
    if spec["kind"] == "paycheck":
        text = (f"Expect {spec['label']} to be {fmt(spec['amount_minor'], currency)} a paycheck from {d(spec['starts'])}"
                + (f" through {d(spec['ends'])}" if spec["ends"] else " on"))
    else:
        a = spec["amount_minor"]
        text = (f"Expect {spec['label']}: {fmt(a, currency)} coming in on {d(spec['starts'])}" if a > 0
                else f"Expect {spec['label']}: {fmt(-a, currency)} going out on {d(spec['starts'])}")
    text += ", in the forecast" + ("" if shared else ". Only you will see it")
    return text + "."


def create(db: sqlite3.Connection, audience: Audience, actor_id: str, spec: dict[str, Any]) -> str:
    require_member(db, audience.space_id, actor_id)
    # Counted per audience: the space's, and each person's own, so nobody fills a cap with entries
    # that others can't see to clear (like memories, conversation.py).
    n = db.execute("SELECT count(*) FROM expected_money WHERE space_id = ? AND removed_at IS NULL "
                   "AND audience = ? AND audience_user_id IS ?",
                   (audience.space_id, "shared" if audience.is_shared else "private", audience.user_id)).fetchone()[0]
    if n >= MAX_ACTIVE:
        raise ExpectedError(f"at most {MAX_ACTIVE} at a time; remove some that are done")
    eid = new_id("exp")
    with transaction(db):
        db.execute("INSERT INTO expected_money (id, space_id, audience, audience_user_id, kind, label, source_key, "
                   "amount_minor, starts, ends, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (eid, audience.space_id, "shared" if audience.is_shared else "private", audience.user_id,
                    spec["kind"], spec["label"], spec["source_key"], spec["amount_minor"], spec["starts"], spec["ends"],
                    actor_id, now()))
        audit(db, audience.space_id, actor_id, "expected_money_added", expected_id=eid)
    return eid


def get(db: sqlite3.Connection, audience: Audience, expected_id: Any) -> sqlite3.Row:
    try:
        eid = check_id(expected_id, "exp")
    except ValueError:
        raise ExpectedError("id must be one from the forecast tool") from None
    where, params = _visible_sql(audience)
    row = db.execute(f"SELECT * FROM expected_money WHERE id = ? AND {where}", [eid, *params]).fetchone()
    if row is None:
        raise ExpectedError("not found")
    return row


def remove(db: sqlite3.Connection, audience: Audience, actor_id: str, expected_id: str) -> None:
    require_member(db, audience.space_id, actor_id)
    row = get(db, audience, expected_id)
    with transaction(db):
        db.execute("UPDATE expected_money SET removed_at = ? WHERE id = ?", (now(), row["id"]))
        audit(db, audience.space_id, actor_id, "expected_money_removed", expected_id=row["id"])


def describe_remove(row: sqlite3.Row, currency: str) -> str:
    return f"Stop expecting {row['label']} ({fmt(abs(row['amount_minor']), currency)}) in the forecast."
