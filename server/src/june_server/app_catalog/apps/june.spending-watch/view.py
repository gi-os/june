"""Spending Watch's page: this month by category, against your limit."""

import datetime as dt
import json
import sys

from watch import limit, spending

request = json.load(sys.stdin)
today = dt.date.fromisoformat(request.get("today") or dt.date.today().isoformat())
totals = spending((request.get("data") or {}).get("money") or {}, today)
most = limit(request.get("settings") or {})
over = [name for name, spent in totals.items() if spent > most]
blocks = [
    {"type": "heading", "text": today.strftime("Spending in %B")},
    {"type": "stats", "items": [{"label": "Over the limit", "value": str(len(over)), "detail": f"of {len(totals)} categories",
                                 "tone": "warn" if over else "good"}]},
    *[{"type": "progress", "label": name, "value": float(spent), "max": float(most), "detail": f"${spent:.2f} of ${most:.0f}",
       "tone": "bad" if spent > most else "neutral"} for name, spent in totals.items()],
]
if not totals:
    blocks.append({"type": "text", "text": "No spending yet this month", "style": "caption"})
print(json.dumps({"blocks": blocks, "summary": f"{len(over)} over the limit" if over else "All under the limit"}))
