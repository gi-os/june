"""The sample server's apps: one Budget, with invented numbers, so the phone's sample mode has something to show.

It is the budget app that ships with the server (``bundled_apps/budget.py``), run right here: the code is
in this repository and the numbers are made up, so it needs no sandbox. The runner refuses any other code.
"""

from __future__ import annotations

import datetime as dt
import json
import random
from decimal import Decimal
from pathlib import Path

from . import clock, sample_life
from .apps import Apps, Outcome

BUDGET = Path(__file__).parent / "bundled_apps" / "budget.py"
SAMPLE_ID = "app_5a3c0b01"
SAMPLE_LIMITS = {"Groceries": "300.00", "Eating out": "120.00", "Coffee": "40.00", "Transport": "60.00"}

# name, category, the least and the most one costs
_SHOPS = (
    ("Greengrocer", "Groceries", 12, 45),
    ("Bakery", "Groceries", 3, 9),
    ("Corner Café", "Coffee", 3, 8),
    ("City Transit", "Transport", 2, 6),
    ("The Green Table", "Eating out", 24, 58),
    ("Streaming", "Subscriptions", 9, 11),
    ("Hardware store", "Home", 10, 40),
    ("Pharmacy", "Health", 5, 20),
)


def budget_code() -> str:
    return BUDGET.read_text(encoding="utf-8")


def money_data() -> dict:
    """Accounts and this month's transactions, made up the same way every time within a month."""
    today = clock.today()
    first = today.replace(day=1)
    rng = random.Random(first.toordinal())
    transactions = []
    for offset in range((today - first).days + 1):
        day = first + dt.timedelta(days=offset)
        for number in range(rng.randint(1, 3)):
            name, category, least, most = rng.choice(_SHOPS)
            amount = Decimal(rng.randint(least * 100, most * 100)) / 100
            transactions.append(
                {
                    "id": f"txn_s{day:%Y%m%d}{number}",
                    "name": name,
                    "amount": {"amount": f"-{amount:.2f}", "currency": "USD"},
                    "date": day.isoformat(),
                    "account_id": "acct_card" if number % 2 else "acct_everyday",
                    "category": category,
                }
            )
    accounts = [
        {"id": a.id, "name": a.name, "kind": a.kind, "balance": {"amount": a.balance.amount, "currency": a.balance.currency}}
        for a in sample_life.money_overview().accounts
    ]
    return {"accounts": accounts, "transactions": transactions}


class BundledRunner:
    """Runs the budget app that ships with the server, in this process, and no other code."""

    def __init__(self) -> None:
        self.code = budget_code()

    def run(self, folder: Path, request: dict) -> Outcome:
        try:
            if (folder / "app.py").read_text(encoding="utf-8") != self.code:
                return Outcome(problem="the sample server runs only its own app")
            namespace: dict = {"__name__": "bundled_budget"}
            exec(compile(self.code, "budget.py", "exec"), namespace)  # noqa: S102 (our own file, in this repository)
            return Outcome(output=namespace["run"](json.loads(json.dumps(request))))
        except Exception as problem:  # the sample app is ours, but a bug in it must not take the server down
            return Outcome(problem=type(problem).__name__)


def sample_apps(root: Path, data) -> Apps:
    """The sample server's apps: its one Budget, with limits already set."""
    apps = Apps(root=root, data=data, runner=BundledRunner())
    apps.make("Budget", "sage", budget_code(), ["money"], app_id=SAMPLE_ID, state={"limits": dict(SAMPLE_LIMITS)}, origin="shipped")
    apps.first_run(SAMPLE_ID)  # so the list already has its summary
    return apps
