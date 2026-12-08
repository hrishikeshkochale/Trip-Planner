import random
from functools import lru_cache

import pytest

from trip_planner.expenses import Ledger, LedgerError, settle_up, to_cents


def ledger(members=("H", "S", "A", "D")):
    return Ledger(list(members))


def test_original_notebook_example():
    # The v1 notebook: H paid 400 for food, S paid 100 for kayaks, four people.
    g = ledger()
    g.add("H", 400, "Food", "food")
    g.add("S", 100, "Kayak", "activities")
    assert g.balances() == {"H": 27500, "S": -2500, "A": -12500, "D": -12500}
    transfers = settle_up(g.balances())
    assert sum(a for *_, a in transfers) == 27500 and all(c == "H" for _, c, _ in transfers)


def test_helpful_errors():
    g = ledger()
    with pytest.raises(LedgerError, match="not in this group"):
        g.add("Car rental", 300, "300")
    with pytest.raises(LedgerError, match="same name"):
        Ledger(["Sam", "sam"])
    with pytest.raises(LedgerError, match="Category"):
        g.add("H", 5, "Snacks", "snacks")


@pytest.mark.parametrize("bad", ["abc", "-5", "0", ""])
def test_bad_amounts(bad):
    with pytest.raises(LedgerError):
        to_cents(bad)


def test_amount_parsing_and_case_insensitive_names():
    assert to_cents("$1,200.50") == 120050 and to_cents(0.1) == 10
    g = ledger(["Hrishi", "Sam"])
    g.add("hrishi", 10, "Coffee")
    assert g.expenses[0].payer == "Hrishi"


def test_odd_cents_are_never_lost():
    g = ledger(["A", "B", "C"])
    g.add("A", "10.00", "Taxi", "transport")
    assert sorted(g.shares().values()) == [333, 333, 334]
    g.add("B", 20, "Museum", "activities", split_among=["B", "C"])
    assert g.shares()["A"] == 334 or g.shares()["A"] == 333
    assert sum(g.balances().values()) == 0


def test_save_and_load(tmp_path):
    g = ledger()
    g.add("H", 12.5, "Lunch", "food", ["H", "S"])
    g.save(tmp_path / "l.json")
    again = Ledger.load(tmp_path / "l.json")
    assert again.balances() == g.balances() and again.expenses[0].split_among == ["H", "S"]


def brute_force_min_transfers(balance):
    """Minimum transfers = people with a non-zero balance minus the most zero-sum groups they split into."""
    values = [v for v in balance.values() if v]
    n = len(values)

    @lru_cache(maxsize=None)
    def best(mask):
        if mask == 0:
            return 0
        first = (mask & -mask).bit_length() - 1
        result = 0
        sub = mask
        while sub:
            if sub >> first & 1 and sum(values[i] for i in range(n) if sub >> i & 1) == 0:
                result = max(result, 1 + best(mask & ~sub))
            sub = (sub - 1) & mask
        return result

    return n - best((1 << n) - 1)


@pytest.mark.parametrize("seed", range(40))
def test_greedy_settle_up_is_near_optimal(seed):
    rng = random.Random(seed)
    names = [f"P{i}" for i in range(rng.randint(2, 7))]
    g = Ledger(names)
    for _ in range(rng.randint(1, 8)):
        g.add(rng.choice(names), rng.choice([10, 20, 30, 45.5, 60]), "x",
              split_among=rng.sample(names, rng.randint(1, len(names))))
    bal = g.balances()
    transfers = settle_up(bal)
    after = dict(bal)
    for d, c, cents in transfers:
        after[d] += cents
        after[c] -= cents
    assert all(v == 0 for v in after.values())
    assert len(transfers) <= brute_force_min_transfers(bal) + 1
