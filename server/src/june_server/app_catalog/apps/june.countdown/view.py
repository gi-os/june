"""Countdown: days left until the dates you add. It reads none of your data and reaches nothing."""

import datetime as dt
import json
import sys

request = json.load(sys.stdin)
state = request.get("state") or {}
dates = [item for item in state.get("dates", []) if isinstance(item, dict)]
today = dt.date.fromisoformat(request.get("today") or dt.date.today().isoformat())
message = None

if request.get("action") == "add":
    values = request.get("values") or {}
    title = str(values.get("title", "")).strip()[:60]
    try:
        when = dt.date.fromisoformat(str(values.get("date", "")))
    except ValueError:
        when = None
    if title and when:
        dates.append({"title": title, "date": when.isoformat()})
        message = f"Added {title}"
elif str(request.get("action", "")).startswith("remove-"):
    number = request["action"].split("-", 1)[1]
    dates = [item for n, item in enumerate(dates) if str(n) != number]
    message = "Removed"

dates.sort(key=lambda item: item["date"])
items = []
for number, item in enumerate(dates):
    left = (dt.date.fromisoformat(item["date"]) - today).days
    words = "today" if left == 0 else (f"{left} days" if left > 1 else ("tomorrow" if left == 1 else f"{-left} days ago"))
    items.append({"title": item["title"], "detail": item["date"], "value": words, "tone": "warn" if 0 <= left <= 3 else "neutral",
                  "action_id": f"remove-{number}"})
blocks = [
    {"type": "heading", "text": "Countdown"},
    # A list holds 100 rows at most: more dates go on in lists of their own, each row with its own remove-N.
    *[{"type": "list", "items": items[start:start + 100], **({"empty": "Nothing to count down to yet"} if start == 0 else {})}
      for start in range(0, max(len(items), 1), 100)],
    {"type": "form", "id": "add", "fields": [
        {"id": "title", "label": "What", "kind": "text", "required": True},
        {"id": "date", "label": "When", "kind": "date", "required": True},
    ], "submit": {"action_id": "add", "label": "Add"}},
]
upcoming = next((item for item in items if not item["value"].endswith("ago")), None)
out = {"blocks": blocks, "state": {"dates": dates}}
if upcoming:
    out["summary"] = f"{upcoming['title']}: {upcoming['value']}"
if message:
    out["message"] = message
print(json.dumps(out))
