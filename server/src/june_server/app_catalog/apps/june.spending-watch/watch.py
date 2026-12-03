"""What the view and the background part share: this month's spending by category, and the limit."""

import datetime as dt
from decimal import Decimal, InvalidOperation


def amount(value) -> Decimal:
    """A transaction's amount, as Money ({"amount": "-12.40"}) or a plain decimal string. Money out is negative."""
    if isinstance(value, dict):
        value = value.get("amount")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def spending(money: dict, today: dt.date) -> dict[str, Decimal]:
    month = today.strftime("%Y-%m")
    totals: dict[str, Decimal] = {}
    for item in (money or {}).get("transactions", []):
        if not isinstance(item, dict) or not str(item.get("date", "")).startswith(month):
            continue
        spent = -amount(item.get("amount"))
        if spent > 0:
            category = str(item.get("category") or "Other")[:40]
            totals[category] = totals.get(category, Decimal(0)) + spent
    return dict(sorted(totals.items(), key=lambda pair: -pair[1]))


def limit(settings: dict) -> Decimal:
    try:
        found = Decimal(str((settings or {}).get("limit", "300")).strip().lstrip("$"))
    except (InvalidOperation, ValueError):
        return Decimal(300)
    return found if found > 0 else Decimal(300)
