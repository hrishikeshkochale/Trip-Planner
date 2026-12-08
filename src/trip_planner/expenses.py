"""Split shared trip costs fairly and settle up with as few transfers as practical.

This is where the project started (a notebook that split a Colorado trip four
ways). Money is kept in integer cents so splitting never loses or invents a cent.

Each expense is shared equally by the people it was split among (everyone by
default). A member's balance is what they paid minus their share: positive means
the group owes them. Settling up uses the greedy "largest debtor pays largest
creditor" rule; every transfer clears at least one person, so it needs at most
(people with a non-zero balance - 1) transfers. Finding the true minimum is
NP-hard in general; the tests compare greedy with a brute-force optimum.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

CATEGORIES = ("lodging", "food", "transport", "activities", "other")


class LedgerError(ValueError):
    """Invalid input; the message is meant for the person using the app."""


def to_cents(amount: float | str) -> int:
    """Parse 12.5, "12.50" or "$1,200" into cents."""
    try:
        value = float(str(amount).replace("$", "").replace(",", "").strip())
    except ValueError as err:
        raise LedgerError(f"'{amount}' is not an amount of money") from err
    if value <= 0:
        raise LedgerError("Amounts must be greater than zero")
    return round(value * 100)


@dataclass
class Expense:
    payer: str
    cents: int
    description: str
    category: str = "other"
    split_among: list[str] = field(default_factory=list)  # empty means everyone


@dataclass
class Ledger:
    members: list[str]
    currency: str = "USD"
    expenses: list[Expense] = field(default_factory=list)

    def __post_init__(self) -> None:
        cleaned = [m.strip() for m in self.members if m.strip()]
        if not cleaned:
            raise LedgerError("Add at least one traveller")
        if len({m.lower() for m in cleaned}) != len(cleaned):
            raise LedgerError("Two travellers have the same name; make each name unique")
        self.members = cleaned

    def member(self, name: str) -> str:
        for m in self.members:
            if m.lower() == name.strip().lower():
                return m
        raise LedgerError(f"'{name}' is not in this group. Travellers: {', '.join(self.members)}")

    def add(self, payer: str, amount, description: str, category: str = "other",
            split_among: list[str] | None = None) -> Expense:
        description = description.strip()
        if not description:
            raise LedgerError("Describe what the expense was for")
        category = (category or "other").strip().lower()
        if category not in CATEGORIES:
            raise LedgerError(f"Category must be one of {', '.join(CATEGORIES)}")
        exp = Expense(self.member(payer), to_cents(amount), description, category,
                      [self.member(m) for m in (split_among or [])])
        self.expenses.append(exp)
        return exp

    # -- results ----------------------------------------------------------------------------
    def shares(self) -> dict[str, int]:
        owed: dict[str, int] = defaultdict(int)
        for e in self.expenses:
            group = e.split_among or self.members
            base, remainder = divmod(e.cents, len(group))
            for i, m in enumerate(group):  # leftover cents go one each to the first members
                owed[m] += base + (1 if i < remainder else 0)
        return {m: owed.get(m, 0) for m in self.members}

    def paid(self) -> dict[str, int]:
        totals: dict[str, int] = defaultdict(int)
        for e in self.expenses:
            totals[e.payer] += e.cents
        return {m: totals.get(m, 0) for m in self.members}

    def balances(self) -> dict[str, int]:
        p, s = self.paid(), self.shares()
        return {m: p[m] - s[m] for m in self.members}

    def by_category(self) -> dict[str, int]:
        totals: dict[str, int] = defaultdict(int)
        for e in self.expenses:
            totals[e.category] += e.cents
        return dict(totals)

    def total(self) -> int:
        return sum(e.cents for e in self.expenses)

    # -- storage ----------------------------------------------------------------------------
    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Ledger":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        ledger = cls(data["members"], data.get("currency", "USD"))
        ledger.expenses = [Expense(**e) for e in data.get("expenses", [])]
        return ledger


def settle_up(balance: dict[str, int]) -> list[tuple[str, str, int]]:
    """Transfers (from, to, cents) that bring every balance to zero."""
    if sum(balance.values()) != 0:
        raise ValueError("Balances must sum to zero")
    debtors = {m: -b for m, b in balance.items() if b < 0}
    creditors = {m: b for m, b in balance.items() if b > 0}
    transfers = []
    while debtors:
        d = max(debtors, key=lambda m: (debtors[m], m))
        c = max(creditors, key=lambda m: (creditors[m], m))
        amount = min(debtors[d], creditors[c])
        transfers.append((d, c, amount))
        debtors[d] -= amount
        creditors[c] -= amount
        if debtors[d] == 0:
            del debtors[d]
        if creditors[c] == 0:
            del creditors[c]
    return transfers


def fmt(cents: int, currency: str = "USD") -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) / 100:,.2f} {currency}"
