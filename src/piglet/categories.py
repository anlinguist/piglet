"""Default categories and the mapping from Plaid's personal_finance_category.

Seeded per space so each space can rename, archive or add categories.
Seeded rows carry a stable ``key``, so the provider mapping keeps working after a rename.
"""

from __future__ import annotations

import sqlite3

from .ids import new_id

# (key, name, group)
DEFAULTS: tuple[tuple[str, str, str], ...] = (
    ("income", "Income", "income"),
    ("transfers", "Transfers", "transfer"),
    ("rent_utilities", "Rent & utilities", "needs"),
    ("groceries", "Groceries", "needs"),
    ("transportation", "Transportation", "needs"),
    ("health", "Health", "needs"),
    ("home", "Home", "needs"),
    ("loan_payments", "Loan payments", "needs"),
    ("services", "Services", "needs"),
    ("taxes_giving", "Taxes & giving", "needs"),
    ("fees", "Fees & charges", "needs"),
    ("dining", "Dining", "wants"),
    ("shopping", "Shopping", "wants"),
    ("entertainment", "Entertainment", "wants"),
    ("personal_care", "Personal care", "wants"),
    ("travel", "Travel", "wants"),
    ("uncategorized", "Uncategorized", "other"),
)

# Plaid personal_finance_category: detailed overrides first, then primary.
_DETAILED = {
    "FOOD_AND_DRINK_GROCERIES": "groceries",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "transfers",
}
_PRIMARY = {
    "INCOME": "income",
    "TRANSFER_IN": "transfers",
    "TRANSFER_OUT": "transfers",
    "LOAN_PAYMENTS": "loan_payments",
    "BANK_FEES": "fees",
    "ENTERTAINMENT": "entertainment",
    "FOOD_AND_DRINK": "dining",
    "GENERAL_MERCHANDISE": "shopping",
    "HOME_IMPROVEMENT": "home",
    "MEDICAL": "health",
    "PERSONAL_CARE": "personal_care",
    "GENERAL_SERVICES": "services",
    "GOVERNMENT_AND_NON_PROFIT": "taxes_giving",
    "TRANSPORTATION": "transportation",
    "TRAVEL": "travel",
    "RENT_AND_UTILITIES": "rent_utilities",
}


def key_for_provider(primary: str | None, detailed: str | None) -> str:
    if detailed and detailed in _DETAILED:
        return _DETAILED[detailed]
    if primary and primary in _PRIMARY:
        return _PRIMARY[primary]
    return "uncategorized"


def seed(db: sqlite3.Connection, space_id: str) -> None:
    db.executemany(
        "INSERT OR IGNORE INTO categories (id, space_id, key, name, grp) VALUES (?, ?, ?, ?, ?)",
        [(new_id("cat"), space_id, key, name, grp) for key, name, grp in DEFAULTS],
    )


def ids_by_key(db: sqlite3.Connection, space_id: str) -> dict[str, str]:
    rows = db.execute("SELECT key, id FROM categories WHERE space_id = ? AND key IS NOT NULL",
                      (space_id,))
    return {r["key"]: r["id"] for r in rows}
