"""Budget: spending by category this month, against limits you set. Reads Money.

An app is one program. It reads a JSON request on stdin and prints a JSON answer on stdout:

    in:  {"state": {...}, "data": {"money": {...}}, "today": "2026-12-02", "action": "set_limit"?, "values": {...}?}
    out: {"blocks": [...], "state": {...}, "summary": "...", "message": "..."?}

It runs in a sandbox with no network and no files, so it only works with what it is given.
"""

import json
import sys
from decimal import Decimal, InvalidOperation

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
USUAL = ["Groceries", "Eating out", "Coffee", "Transport", "Subscriptions", "Home", "Health", "Fun", "Other"]


def show(amount, currency):
    """A display value such as $1,234 or $12.50."""
    whole = amount == amount.to_integral_value()
    text = f"{abs(amount):,.0f}" if whole else f"{abs(amount):,.2f}"
    return ("-" if amount < 0 else "") + SYMBOLS.get(currency, currency + " ") + text


def number(text):
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def spending(money, month):
    """Money out this month by category: {category: [total, how many]}, and the currency."""
    found, currency = {}, "USD"
    for transaction in money.get("transactions", []):
        amount = number((transaction.get("amount") or {}).get("amount"))
        if amount is None or amount >= 0 or not str(transaction.get("date", "")).startswith(month):
            continue
        currency = transaction["amount"].get("currency", currency)
        total = found.setdefault(transaction.get("category") or "Other", [Decimal(0), 0])
        total[0] -= amount
        total[1] += 1
    return found, currency


def run(request):
    state = request.get("state") or {}
    limits = dict(state.get("limits") or {})
    action, values, message = request.get("action"), request.get("values") or {}, None
    if action == "set_limit":
        category, limit = values.get("category"), number(values.get("limit"))
        if category and limit is not None and limit > 0:
            limits[category] = str(limit)
            message = f"Limit for {category} saved"
        elif category and limit == 0:
            limits.pop(category, None)
            message = f"Limit for {category} removed"
        elif category:
            message = "Enter 0 or more. 0 removes a limit."  # a negative or odd amount changes nothing

    found, currency = spending(request.get("data", {}).get("money", {}), request["today"][:7])
    spent = sum((total for total, _ in found.values()), Decimal(0))
    limited = sorted(
        ((name, found.get(name, [Decimal(0), 0])[0], number(limit)) for name, limit in limits.items() if (number(limit) or 0) > 0),
        key=lambda row: row[1] / row[2],
        reverse=True,
    )
    left = sum((limit - used for _, used, limit in limited), Decimal(0))
    loose = sorted(((name, row) for name, row in found.items() if name not in limits), key=lambda pair: -pair[1][0])

    stats = [{"label": "Spent", "value": show(spent, currency), "detail": "this month"}]
    if limited:
        stats.append(
            {"label": "Left" if left >= 0 else "Over", "value": show(abs(left), currency), "tone": "good" if left >= 0 else "bad"}
        )
    if found:
        top = max(found, key=lambda name: found[name][0])
        stats.append({"label": "Most on", "value": top, "detail": show(found[top][0], currency)})
    blocks = [{"type": "stats", "items": stats}]

    if limited:
        blocks.append({"type": "heading", "text": "Limits"})
        for name, used, limit in limited:
            tone = "bad" if used >= limit else "warn" if used >= limit * Decimal("0.8") else "good"
            detail = f"{show(limit - used, currency)} left" if used < limit else f"{show(used - limit, currency)} over"
            blocks.append({"type": "progress", "label": name, "value": float(used), "max": float(limit), "detail": detail, "tone": tone})
    if loose or not limited:
        blocks.append({"type": "heading", "text": "No limit" if limited else "This month"})
        items = [
            {"title": name, "detail": f"{row[1]} purchase" + ("" if row[1] == 1 else "s"), "value": show(row[0], currency)}
            for name, row in loose
        ]
        blocks.append({"type": "list", "items": items, "empty": "No spending yet"})

    categories = sorted(set(USUAL) | set(found) | set(limits))
    blocks += [
        {"type": "heading", "text": "Set a limit"},
        {
            "type": "form",
            "id": "limit",
            "fields": [
                {"id": "category", "label": "Category", "kind": "choice", "choices": categories, "required": True},
                {"id": "limit", "label": "Limit", "kind": "money", "required": True},
            ],
            "submit": {"action_id": "set_limit", "label": "Save"},
        },
        {"type": "text", "text": "Enter 0 to remove a limit.", "style": "caption"},
    ]
    if limited:
        summary = f"{show(left, currency)} left this month" if left >= 0 else f"{show(-left, currency)} over this month"
    else:
        summary = f"{show(spent, currency)} spent this month" if found else "No spending yet"
    answer = {"blocks": blocks, "state": {"limits": limits}, "summary": summary}
    if message:
        answer["message"] = message
    return answer


def main():
    json.dump(run(json.load(sys.stdin)), sys.stdout)


if __name__ == "__main__":
    main()
