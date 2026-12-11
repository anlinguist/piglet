"""Read queries over a ``Scope``: the backends of the agent's tools and the app's screens.

Every query filters on ``scope.sql()``. There is no way to call these without a
scope, and no parameter that widens one: an ``account_id`` outside the scope simply
matches nothing.

Definitions used throughout:

* **Spending** = money out minus refunds, over transactions that aren't removed, aren't
  paired transfers, and aren't in an income or transfer category.
* **Income** = net amount in income categories, excluding paired transfers.
* **Piggy banks** (the budget, ``piggy_banks.status``) are space objects, so they count
  only space-shared accounts with ``include_in_budget``. That way both members see the
  same numbers in every thread, private or shared.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

from .scope import Scope

MAX_TRANSACTIONS = 200
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")

_SPENDING_WHERE = ("t.removed_at IS NULL AND t.is_transfer = 0 "
                   "AND COALESCE(c.grp, 'other') NOT IN ('income', 'transfer')")


class QueryError(ValueError):
    """Bad arguments. The message is safe to show to the model and the user."""


def _date(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise QueryError(f"{name} must be YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def _month_bounds(month: str) -> tuple[str, str]:
    if not isinstance(month, str) or not _MONTH_RE.match(month):
        raise QueryError("month must be YYYY-MM")
    y, m = int(month[:4]), int(month[5:])
    if not 1 <= m <= 12:
        raise QueryError("month must be YYYY-MM")
    end = date(y + (m == 12), m % 12 + 1, 1)
    return f"{month}-01", date.fromordinal(end.toordinal() - 1).isoformat()


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def accounts(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    where, params = scope.sql("a.id")
    rows = db.execute(
        f"""SELECT a.id, a.name, a.mask, a.type, a.subtype, a.currency, a.visibility,
                   a.include_in_budget, c.institution_name, c.status AS connection_status,
                   u.display_name AS linked_by, c.owner_user_id AS linked_by_id, c.id AS connection_id,
                   a.hidden, b.as_of_date, b.current_minor, b.available_minor, b.limit_minor
            FROM accounts a
            JOIN connections c ON c.id = a.connection_id
            JOIN users u ON u.id = c.owner_user_id
            LEFT JOIN balance_snapshots b ON b.account_id = a.id
                 AND b.as_of_date = (SELECT max(as_of_date) FROM balance_snapshots WHERE account_id = a.id)
            WHERE {where} ORDER BY c.institution_name, a.name""", params).fetchall()
    return [dict(r) for r in rows]


def holdings(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    """Investment positions on visible accounts, biggest first."""
    where, params = scope.sql("h.account_id")
    rows = db.execute(
        f"""SELECT h.account_id, a.name AS account, a.mask, s.name AS security, s.ticker, s.type,
                   h.quantity, h.price_minor, h.value_minor, h.cost_basis_minor, h.currency
            FROM holdings h JOIN accounts a ON a.id = h.account_id JOIN securities s ON s.id = h.security_id
            WHERE {where} ORDER BY h.value_minor DESC""", params).fetchall()
    return [dict(r) for r in rows]


def liabilities(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    """Card and loan terms on visible accounts, with each one's latest balance."""
    where, params = scope.sql("l.account_id")
    rows = db.execute(
        f"""SELECT l.*, a.name AS account, a.mask, a.type, a.subtype, a.currency, b.current_minor AS balance_minor
            FROM liabilities l JOIN accounts a ON a.id = l.account_id
            LEFT JOIN balance_snapshots b ON b.account_id = a.id
                 AND b.as_of_date = (SELECT max(as_of_date) FROM balance_snapshots WHERE account_id = a.id)
            WHERE {where} ORDER BY l.kind, a.name""", params).fetchall()
    return [dict(r) for r in rows]


def net_worth(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    """Per currency: what visible accounts hold (cash and investments) minus what's owed on them
    (cards and loans), from each account's latest balance."""
    totals: dict[str, dict[str, int]] = {}
    for a in accounts(db, scope):
        if a["current_minor"] is None:
            continue
        t = totals.setdefault(a["currency"], {"cash_minor": 0, "investments_minor": 0, "owed_minor": 0})
        if a["type"] == "depository":
            t["cash_minor"] += a["current_minor"]
        elif a["type"] == "investment":
            t["investments_minor"] += a["current_minor"]
        elif a["type"] in ("credit", "loan"):
            t["owed_minor"] += a["current_minor"]  # Plaid reports what's owed as a positive balance
    return [{"currency": cur, **t, "net_minor": t["cash_minor"] + t["investments_minor"] - t["owed_minor"]}
            for cur, t in sorted(totals.items())]


def transactions(db: sqlite3.Connection, scope: Scope, *, query: str | None = None,
                 date_from: str | None = None, date_to: str | None = None,
                 category_id: str | None = None, account_id: str | None = None,
                 min_amount_minor: int | None = None, max_amount_minor: int | None = None,
                 include_transfers: bool = True, limit: int = 50) -> list[dict[str, Any]]:
    where, params = scope.sql("t.account_id")
    clauses = [where, "t.removed_at IS NULL"]
    if query:
        clauses.append("(t.merchant_name LIKE ? ESCAPE '\\' OR t.raw_description LIKE ? ESCAPE '\\' "
                       "OR t.note LIKE ? ESCAPE '\\')")
        params += [_like(query)] * 3
    if (d := _date(date_from, "date_from")) is not None:
        clauses.append("t.date >= ?")
        params.append(d)
    if (d := _date(date_to, "date_to")) is not None:
        clauses.append("t.date <= ?")
        params.append(d)
    if category_id:
        clauses.append("t.category_id = ?")
        params.append(category_id)
    if account_id:
        clauses.append("t.account_id = ?")
        params.append(account_id)
    if min_amount_minor is not None:
        clauses.append("abs(t.amount_minor) >= ?")
        params.append(int(min_amount_minor))
    if max_amount_minor is not None:
        clauses.append("abs(t.amount_minor) <= ?")
        params.append(int(max_amount_minor))
    if not include_transfers:
        clauses.append("t.is_transfer = 0 AND COALESCE(c.grp, 'other') != 'transfer'")
    limit = max(1, min(int(limit), MAX_TRANSACTIONS))
    rows = db.execute(
        f"""SELECT t.id, t.date, t.pending, t.amount_minor, t.currency, t.merchant_name,
                   t.raw_description AS description, t.is_transfer, t.note, t.budget_excluded,
                   t.piggy_bank_id, c.grp AS category_group, a.visibility AS account_visibility,
                   a.include_in_budget, c.id AS category_id, c.name AS category, a.id AS account_id,
                   a.name AS account, a.mask
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {' AND '.join(clauses)}
            ORDER BY t.date DESC, t.id DESC LIMIT ?""", [*params, limit]).fetchall()
    return [dict(r) for r in rows]


_GROUPS = {
    "category": ("c.id", "COALESCE(c.name, 'Uncategorized')"),
    "merchant": ("COALESCE(t.merchant_name, t.raw_description)", "COALESCE(t.merchant_name, t.raw_description)"),
    "account": ("a.id", "a.name || COALESCE(' ••' || a.mask, '')"),
    "member": ("u.id", "u.display_name"),
    "month": ("substr(t.date, 1, 7)", "substr(t.date, 1, 7)"),
}


def spending(db: sqlite3.Connection, scope: Scope, *, date_from: str, date_to: str,
             group_by: str = "category", limit: int = 25) -> list[dict[str, Any]]:
    if group_by not in _GROUPS:
        raise QueryError(f"group_by must be one of {sorted(_GROUPS)}")
    key, label = _GROUPS[group_by]
    where, params = scope.sql("t.account_id")
    rows = db.execute(
        f"""SELECT {key} AS key, {label} AS label, -sum(t.amount_minor) AS spent_minor,
                   count(*) AS transactions, t.currency
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            JOIN connections cn ON cn.id = a.connection_id
            JOIN users u ON u.id = cn.owner_user_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND {_SPENDING_WHERE} AND t.date BETWEEN ? AND ?
            GROUP BY {key}, t.currency
            ORDER BY {"key DESC" if group_by == "month" else "spent_minor DESC"} LIMIT ?""",
        [*params, _date(date_from, "date_from"), _date(date_to, "date_to"), max(1, min(limit, 100))],
    ).fetchall()
    return [dict(r) for r in rows]


# Bills: loans (mortgage, car), rent and utilities, and insurance (by the latest charge's Plaid
# category, since Insurance has no category of its own). Everything else recurring is a subscription.
BILL_CATEGORIES = ("loan_payments", "rent_utilities")
BILL_DETAILED = ("LOAN_PAYMENTS", "RENT_AND_UTILITIES", "GENERAL_SERVICES_INSURANCE")
RECURRING_KINDS = ("subscriptions", "bills", "all")


def recurring(db: sqlite3.Connection, scope: Scope, *, include_stale: bool = False,
              kind: str = "all") -> list[dict[str, Any]]:
    """Recurring charges on visible accounts (``recurring.py`` detects them), soonest first.
    ``kind``: subscriptions (not loans, rent, utilities or insurance), bills (only those) or all. Series
    a person dismissed are left out."""
    if kind not in RECURRING_KINDS:
        raise QueryError("kind must be subscriptions, bills or all")
    where, params = scope.sql("rs.account_id")
    statuses = ("active", "stale") if include_stale else ("active",)
    bill = (f"(COALESCE(c.key, '') IN ({','.join('?' * len(BILL_CATEGORIES))}) OR "
            + " OR ".join(f"COALESCE(lt.provider_category_detailed, '') LIKE '{d}%'" for d in BILL_DETAILED) + ")")
    which = {"subscriptions": f"AND NOT {bill}", "bills": f"AND {bill}", "all": ""}[kind]
    # Never recurring (recurring.py drops these on the next sync; this keeps an older series out
    # until then): card interest and bank fees, and personal-care appointments other than gyms.
    never = ("AND COALESCE(c.key, '') NOT IN ('fees', 'dining', 'groceries') AND COALESCE(lt.provider_category_detailed, '') NOT LIKE 'BANK_FEES%' "
             "AND NOT (COALESCE(c.key, '') = 'personal_care' AND COALESCE(lt.provider_category_detailed, '') "
             "!= 'PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS')")
    rows = db.execute(
        f"""SELECT rs.id, rs.merchant_name, rs.cadence, rs.amount_kind, rs.currency, rs.expected_amount_minor,
                   rs.last_amount_minor, rs.previous_amount_minor, rs.last_date, rs.next_expected_date,
                   rs.status, rs.account_id, a.name AS account, a.mask, c.name AS category,
                   rs.paid_back_at IS NOT NULL AS paid_back
            FROM recurring_series rs
            JOIN accounts a ON a.id = rs.account_id
            LEFT JOIN categories c ON c.id = rs.category_id
            LEFT JOIN transactions lt ON lt.id = rs.last_txn_id
            WHERE {where} AND rs.status IN ({",".join("?" * len(statuses))}) AND rs.not_recurring = 0 {which} {never}
            ORDER BY rs.status, rs.next_expected_date, rs.merchant_name""",
        [*params, *statuses, *(BILL_CATEGORIES if which else ())]).fetchall()
    return [dict(r) for r in rows]


def income_deposits(db: sqlite3.Connection, scope: Scope, *, date_from: str) -> list[dict[str, Any]]:
    """Money in, in income categories (not transfers between the space's own accounts), on visible
    accounts since ``date_from``, oldest first: what a paycheck looks like (piggy_views.detect_paydays)."""
    _date(date_from, "date_from")
    where, params = scope.sql("t.account_id")
    rows = db.execute(
        f"""SELECT t.date, t.amount_minor, t.currency, t.account_id,
                   COALESCE(t.merchant_name, t.raw_description) AS source
            FROM transactions t JOIN categories c ON c.id = t.category_id
            WHERE {where} AND t.removed_at IS NULL AND t.is_transfer = 0 AND t.pending = 0
              AND c.grp = 'income' AND t.amount_minor > 0 AND t.date >= ?
            ORDER BY t.date, t.id""", [*params, date_from]).fetchall()
    return [dict(r) for r in rows]


def cash_flow(db: sqlite3.Connection, scope: Scope, *, date_from: str,
              date_to: str) -> list[dict[str, Any]]:
    """Income, spending and net per currency for the period."""
    where, params = scope.sql("t.account_id")
    rows = db.execute(
        f"""SELECT t.currency,
                   sum(CASE WHEN c.grp = 'income' AND t.is_transfer = 0 THEN t.amount_minor ELSE 0 END) AS income_minor,
                   -sum(CASE WHEN {_SPENDING_WHERE} THEN t.amount_minor ELSE 0 END) AS spending_minor
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where} AND t.removed_at IS NULL AND t.date BETWEEN ? AND ?
            GROUP BY t.currency""",
        [*params, _date(date_from, "date_from"), _date(date_to, "date_to")],
    ).fetchall()
    return [{**dict(r), "net_minor": r["income_minor"] - r["spending_minor"]} for r in rows]


def categories(db: sqlite3.Connection, scope: Scope) -> list[dict[str, Any]]:
    rows = db.execute("SELECT id, name, grp FROM categories WHERE space_id = ? AND archived = 0 "
                      "ORDER BY grp, name", (scope.space_id,)).fetchall()
    return [dict(r) for r in rows]
