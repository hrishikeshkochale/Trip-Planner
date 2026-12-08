from datetime import date

import pytest

from conftest import demo_request
from trip_planner.planner import (PACES, Services, TripRequest, _minutes, build_plan, day_windows, find_airports)


def test_demo_plan_end_to_end(demo_plan):
    p = demo_plan
    assert p.sample_data and not p.warnings
    assert p.flight.airlines == "Example Air" and p.return_flight.depart.startswith("2026-12-19")
    assert p.hotel.name == "Demo Suites Opera"
    assert p.budget.fits and p.budget.total < 5200
    assert not p.transfer.estimated  # recorded OSM route
    assert [d.date for d in p.days] == ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19"]


def test_travel_days_have_no_sightseeing(demo_plan):
    first, arrival, last = demo_plan.days[0], demo_plan.days[1], demo_plan.days[-1]
    assert not first.stops and "Fly EWR 21:00" in first.notes[0]
    assert "Land CDG 10:20" in arrival.notes[0]
    assert arrival.stops and _minutes(arrival.stops[0].arrive) > _minutes("11:30")
    assert not last.stops and "be at the airport by 07:30" in last.notes[0]


def test_no_place_twice_and_extras_are_new(demo_plan):
    used = [s.place.qid for d in demo_plan.days for s in d.stops]
    assert len(used) == len(set(used)) >= 8
    assert not set(used) & {p.qid for p in demo_plan.extras}


def test_famous_places_make_the_cut(demo_plan):
    names = {s.place.name for d in demo_plan.days for s in d.stops}
    assert {"Eiffel Tower", "Louvre Museum", "Musée d'Orsay", "Notre-Dame de Paris"} <= names


def test_days_fit_their_windows(demo_plan):
    for d in demo_plan.days:
        for a, b in zip(d.stops, d.stops[1:]):
            assert _minutes(a.leave) <= _minutes(b.arrive)
        if d.stops:
            assert _minutes(d.stops[-1].leave) <= _minutes("19:30")


def test_walking_routes_are_real_in_the_demo(demo_plan):
    routed = [d.route for d in demo_plan.days if d.route]
    assert routed and all(not r.estimated for r in routed)
    assert all(len(r.legs) == len(d.stops) + 1 for d, r in ((d, d.route) for d in demo_plan.days if d.route))


def test_long_hops_use_transit_or_car():
    plan = build_plan(demo_request(rent_car=True, fuel_price=1.85), Services.demo())
    modes = {s.mode for d in plan.days for s in d.stops}
    assert "car" in modes and "transit" not in modes
    assert plan.driving.distance_km > 50 and plan.driving.fuel_cost > 0
    assert any(l.category == "Fuel" for l in plan.budget.lines)
    assert plan.rental_links and plan.rental_desks


def test_paces_change_the_number_of_stops():
    counts = {}
    for pace in PACES:
        plan = build_plan(demo_request(pace=pace), Services.demo())
        counts[pace] = sum(len(d.stops) for d in plan.days)
    assert counts["relaxed"] < counts["balanced"] < counts["packed"]


def test_user_choice_overrides_the_optimizer():
    plan = build_plan(demo_request(), Services.demo(), flight_choice=3, hotel_choice="Example Inn Montmartre")
    assert plan.flight.legs[0].number == "ND 614" and plan.hotel.name == "Example Inn Montmartre"
    assert any("picked by you" in n for n in plan.budget.notes)


def test_tight_budget_is_flagged():
    plan = build_plan(demo_request(budget=1500), Services.demo())
    assert plan.budget.fits is False and plan.budget.nothing_fits


def test_day_windows_without_flights():
    req = demo_request(start="2027-05-01", end="2027-05-03")
    w = day_windows(req, None, None, 45)
    assert w[0][0] == _minutes("14:00") and w[-1][1] == _minutes("12:00") and w[1] == (570, 1020)


def test_day_windows_with_overnight_flight():
    req = demo_request(start="2027-05-01", end="2027-05-06")
    w = day_windows(req, "2027-05-02 07:55", "2027-05-06 18:00", 40)
    assert w[0] == (0, 0)  # in the air
    assert w[1][0] == _minutes("07:55") + 40 + 60  # landing, transfer, an hour to check in
    assert w[-1][1] == _minutes("18:00") - 180 - 40


def test_iata_code_resolves_to_its_city(demo):
    loc, aps = find_airports(demo.http, "CDG")
    assert [a.iata for a in aps] == ["CDG"] and loc.name == "Paris" and loc.timezone == "Europe/Paris"


@pytest.mark.parametrize("kw,msg", [
    (dict(end="2026-12-01"), "before"),
    (dict(pace="sprint"), "pace"),
    (dict(style="backpacker"), "style"),
    (dict(interests=["beaches"]), "Unknown interest"),
    (dict(adults=0), "adult"),
    (dict(budget=-5), "positive"),
])
def test_request_validation(kw, msg):
    with pytest.raises(ValueError, match=msg):
        demo_request(**kw)


def test_offline_destination_fails_gracefully():
    # Demo data has no Lisbon: the planner must fail with a clear provider error, not a crash.
    from trip_planner.http import ProviderError

    with pytest.raises(ProviderError, match="Offline mode"):
        build_plan(demo_request(destination="Lisbon"), Services.demo())
