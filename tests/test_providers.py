from datetime import date

import pytest

from trip_planner.http import FixtureHttp, Http, ProviderError, _cache_key
from trip_planner.providers import airports, cars, currency, geocode, routing, serpapi, weather


def test_geocode_and_country_hint(demo):
    assert geocode.resolve(demo.http, "Paris").country_code == "FR"
    assert geocode.resolve(demo.http, "Paris, Texas").region == "Texas"
    assert geocode.resolve(demo.http, "Paris, US").country_code == "US"


def test_geocode_unknown_place_is_a_clear_error():
    class Empty(Http):
        def get_json(self, *a, **k):
            return {}

    with pytest.raises(ProviderError, match="Could not find"):
        geocode.resolve(Empty(), "Nowhereville")


def test_nearest_airports():
    nyc = [a.iata for a in airports.nearest(40.71427, -74.00597)]
    assert set(nyc) == {"JFK", "LGA", "EWR"}
    kyoto = [a.iata for a in airports.nearest(35.02107, 135.75385)]
    assert "ITM" in kyoto and "KIX" in kyoto  # Kyoto has no airport of its own
    assert airports.by_code("cdg").name.startswith("Charles de Gaulle")


def test_forecast_inside_window(demo):
    w = weather.trip_weather(demo.http, 48.85341, 2.3488, date(2026, 12, 14), date(2026, 12, 18), today=date(2026, 12, 7))
    assert w.kind == "forecast" and len(w.days) == 5
    assert w.for_day("2026-12-14").summary == "Light rain" and w.for_day("2026-12-14").wet


def test_typical_weather_far_ahead(demo):
    w = weather.trip_weather(demo.http, 48.85341, 2.3488, date(2026, 12, 14), date(2026, 12, 18), today=date(2026, 9, 1))
    assert w.kind == "typical" and "2023 to 2025" in w.note
    assert w.days[0].t_max == pytest.approx((8.2 + 4.9 + 7.2) / 3, abs=0.05)


def test_currency_conversion(demo):
    rates = currency.latest(demo.http, "USD")
    assert rates.convert(100, "USD", "EUR") == pytest.approx(92.039)
    assert rates.convert(92.039, "EUR", "USD") == pytest.approx(100)
    assert rates.convert(1, "EUR", "JPY") == pytest.approx(160.43 / 0.92039)
    with pytest.raises(ProviderError):
        rates.convert(1, "USD", "XYZ")
    assert currency.currency_for("fr") == "EUR" and currency.currency_for("VN") is None


def test_routing_uses_recorded_route_and_falls_back_offline(demo):
    real = routing.route(demo.http, [(49.00896, 2.55412), (48.87180, 2.33230)], "car")
    assert not real.estimated and real.distance_km == pytest.approx(29.43, abs=0.01)
    est = routing.route(demo.http, [(48.0, 2.0), (48.01, 2.0)], "foot")
    assert est.estimated and est.distance_km == pytest.approx(1.112 * 1.25, abs=0.01)


def test_flight_parsing(demo):
    res = serpapi.search_flights(demo.http, ["JFK"], ["CDG"], "2026-12-14", "2026-12-19", 2, key="demo")
    by_price = sorted(res.options, key=lambda o: o.price)
    cheapest = by_price[0]
    assert cheapest.stops == 1 and cheapest.route == "JFK > KEF > CDG" and cheapest.duration == "10h 25m"
    assert sum(o.best for o in res.options) == 2
    assert res.price_level == "typical" and res.typical_range == (850, 1400)


def test_hotel_and_local_parsing(demo):
    hotels = serpapi.search_hotels(demo.http, "Paris, France", "2026-12-15", "2026-12-19", key="demo")
    opera = next(h for h in hotels if h.name == "Demo Suites Opera")
    assert opera.nightly == 236 and opera.total == 944 and opera.stars == 4 and opera.free_cancellation
    food = serpapi.search_local(demo.http, "restaurants", 48.87, 2.33, key="demo")
    assert food[0].price_range == (20, 30)


def test_serpapi_without_key_explains_what_to_do():
    with pytest.raises(ProviderError, match="SERPAPI_API_KEY"):
        serpapi.search_flights(Http(), ["JFK"], ["CDG"], "2026-12-14", key="")


def test_driving_cost_needs_a_fuel_price_for_money():
    c = cars.driving_cost(300, 6.0)
    assert c.fuel_litres == 18 and c.fuel_cost is None
    assert cars.driving_cost(300, 6.0, 1.9, "EUR").fuel_cost == pytest.approx(34.2)
    links = cars.rental_links("CDG", "Paris", "2026-12-15", "2026-12-19")
    assert all(u.startswith("https://www.google.com/") for u in links.values())


def test_fixture_matching_rules(tmp_path):
    f = tmp_path / "fx.json"
    f.write_text('{"entries": ['
                 '{"host": "a.com", "path": "/x", "params": {"q": "car rental*"}, "body": {"hit": "rental"}},'
                 '{"host": "a.com", "path": "/x", "params": {"t": "*"}, "body": {"hit": "token"}},'
                 '{"host": "a.com", "path_prefix": "/r/", "params": {}, "body": {"hit": "prefix"}}]}')
    http = FixtureHttp(f)
    assert http.get_json("https://a.com/x", {"q": "Car rental near CDG"})["hit"] == "rental"
    assert http.get_json("https://a.com/x", {"t": "abc"})["hit"] == "token"
    assert http.get_json("https://a.com/r/1,2;3,4")["hit"] == "prefix"
    with pytest.raises(ProviderError, match="Offline"):
        http.get_json("https://a.com/x", {"q": "hotels"})


def test_cache_never_stores_the_api_key(tmp_path):
    assert _cache_key("https://s/x", {"q": 1, "api_key": "secret"}) == _cache_key("https://s/x", {"q": 1, "api_key": "other"})

    class Counting(Http):
        def _fetch(self, url, params, headers):
            self.calls += 1
            return b'{"ok": true}'

    http = Counting(cache_dir=tmp_path)
    assert http.get_json("https://s/x", {"q": 1, "api_key": "secret"}) == {"ok": True}
    assert http.get_json("https://s/x", {"q": 1, "api_key": "secret"}) == {"ok": True}
    assert http.calls == 1
    assert "secret" not in "".join(p.read_text() for p in tmp_path.iterdir())
