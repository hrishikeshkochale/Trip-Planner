import pytest

from trip_planner import budget
from trip_planner.providers.serpapi import FlightLeg, FlightOption, Hotel


def flight(price, stops=0, minutes=440):
    legs = [FlightLeg("Air", f"A{i}", "AAA", "BBB", "2026-01-01 10:00", "2026-01-01 18:00", minutes // (stops + 1))
            for i in range(stops + 1)]
    return FlightOption(price, minutes, legs)


def hotel(name, nightly, rating, stars, nights=4):
    return Hotel(name, "hotel", 48.86, 2.34, nightly, nightly * nights, rating, 100, stars)


FLIGHTS = [flight(900, stops=1, minutes=630), flight(1300)]
HOTELS = [hotel("Cheap", 90, 3.6, 1), hotel("Good", 210, 4.6, 4), hotel("Palace", 650, 4.9, 5)]
ALLOW = budget.daily_allowances("moderate", 1.0)


def test_nothing_over_budget_is_chosen():
    plan = budget.build(4000, "USD", 2, 5, 4, "moderate", ALLOW, FLIGHTS, HOTELS)
    assert plan.fits and plan.total <= 4000
    assert plan.choice.hotel.name != "Palace"


def test_luxury_style_spends_more_when_the_budget_allows():
    cheap = budget.build(9000, "USD", 2, 5, 4, "budget", budget.daily_allowances("budget", 1.0), FLIGHTS, HOTELS)
    lux = budget.build(9000, "USD", 2, 5, 4, "luxury", budget.daily_allowances("luxury", 1.0), FLIGHTS, HOTELS)
    assert cheap.choice.cost < lux.choice.cost
    assert lux.choice.hotel.name == "Palace"


def test_over_budget_reports_the_cheapest_option_and_shortfall():
    plan = budget.build(1500, "USD", 2, 5, 4, "moderate", ALLOW, FLIGHTS, HOTELS)
    assert plan.nothing_fits and not plan.fits
    assert plan.choice.cost == 900 + 360
    assert any("over budget by" in n for n in plan.notes)


def test_no_budget_still_produces_a_plan():
    plan = budget.build(None, "USD", 2, 5, 4, "moderate", ALLOW, FLIGHTS, HOTELS)
    assert plan.fits is None and plan.choice is not None


def test_daily_costs_and_contingency():
    plan = budget.build(None, "USD", 3, 4, 3, "moderate", ALLOW, [], [])
    food = next(l for l in plan.lines if l.category == "Food")
    assert food.amount == 70 * 3 * 4
    daily = sum(l.amount for l in plan.lines if l.kind == "daily")
    cont = next(l for l in plan.lines if l.kind == "contingency")
    assert cont.amount == pytest.approx(daily * budget.CONTINGENCY)
    plan.add_daily(budget.BudgetLine("Fuel", 50))
    assert cont.amount == pytest.approx((daily + 50) * budget.CONTINGENCY)
    assert any("not priced" in n for n in plan.notes)


def test_allowances_convert_and_override():
    eur = budget.daily_allowances("budget", 0.92, {"food": 25, "activities": None})
    assert eur["food"] == 25 and eur["local_transport"] == pytest.approx(8 * 0.92)
    with pytest.raises(ValueError):
        budget.daily_allowances("backpacker", 1.0)
    with pytest.raises(ValueError):
        budget.daily_allowances("budget", 1.0, {"food": -1})


def test_hotel_distance_matters():
    near = Hotel("Near", "hotel", 48.86, 2.34, 200, 800, 4.5, 10, 4)
    far = Hotel("Far", "hotel", 48.70, 2.10, 200, 800, 4.5, 10, 4)
    best, _ = budget.choose([], [far, near], 5000, 4, "moderate", center=(48.86, 2.34))
    assert best.hotel.name == "Near"
