"""Spending Watch's background part. It reaches nothing, so it may read your money; it can only hand June notes."""

import datetime as dt
import json
import sys

from watch import limit, spending

request = json.load(sys.stdin)
today = dt.datetime.fromisoformat(request["now"]).date()
totals = spending((request.get("data") or {}).get("money") or {}, today)
most = limit(request.get("settings") or {})
items, notes = [], []
for name, spent in totals.items():
    key = "".join(ch for ch in name.lower() if ch.isalnum())[:40] or "other"
    item_id = f"category:{key}"
    items.append({"id": item_id, "title": name, "fields": {"spent": f"{spent:.2f}", "limit": f"{most:.2f}", "month": today.strftime("%Y-%m")}})
    if spent > most:
        notes.append({"key": f"over-{key}-{today.strftime('%Y-%m')}", "text": f"{name} is at ${spent:.2f} this month, over your ${most:.2f} limit.",
                      "priority": "normal", "about": [item_id]})
print(json.dumps({"notes": notes[:20], "items": items[:200], "summary": f"{len(notes)} over the limit"}))
