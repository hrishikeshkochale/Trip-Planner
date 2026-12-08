"""Build a complete trip plan from a few inputs.

The steps, in order:

1. Geocode the origin and destination and find the airports near each.
2. Weather for the dates (forecast, or typical weather if the trip is far off).
3. Famous places near the destination (Wikidata), ranked by fame and interests.
4. Live flights and hotels (SerpApi), then the flight and hotel pair that best fits
   the budget (:mod:`trip_planner.budget`).
5. Each day's sightseeing capacity, from the travel pace and the flight times.
6. Places grouped into one compact cluster per day, wetter days given the most
   indoor sights, each day's stops ordered as a short loop from the hotel, then a
   walking route and a timed schedule.
7. Getting around: airport transfer route, car rental links, rental desks and fuel
   cost; restaurants near the hotel.

Every external call goes through :class:`Services`, so the same code runs live, on
cached data, or fully offline from recorded fixtures (demo mode and tests).
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from importlib import resources
from pathlib import Path

from . import budget as budget_mod
from .geo import centroid, distance_matrix, haversine_km, order_stops, balanced_clusters
from .http import FixtureHttp, Http, ProviderError
from .providers import airports as airports_mod
from .providers import cars, currency, geocode, places as places_mod, routing, serpapi, weather as weather_mod
from .providers.airports import Airport
from .providers.geocode import Location
from .providers.places import Place

PACES = {
    # sightseeing hours per full day, day start, lunch minutes, visit-time multiplier
    "relaxed": {"hours": 5.0, "start": "10:00", "lunch": 75, "visit": 1.15},
    "balanced": {"hours": 6.5, "start": "09:30", "lunch": 60, "visit": 1.0},
    "packed": {"hours": 8.5, "start": "09:00", "lunch": 45, "visit": 0.85},
}
DAY_END = "19:30"
WALK_MAX_KM = 2.5  # longer legs use transit (or the rental car)
TRANSIT_KMH, TRANSIT_WAIT = 18.0, 8.0
CAR_KMH, CAR_PARK = 28.0, 10.0
AIRPORT_BEFORE_DEPARTURE_H = 3.0
HOURS_PER_STOP = 1.5  # average visit plus travel, used to decide how many places to pick per day
FILL_RADIUS_KM = 2.0  # a day with spare time takes another famous place this close to its stops
DEMO_TODAY = date(2026, 12, 7)


def demo_fixtures() -> list[Path]:
    root = resources.files("trip_planner").joinpath("data/demo")
    return [Path(str(root.joinpath(name))) for name in ("paris.json", "kyoto.json")]


@dataclass
class Services:
    http: Http
    serpapi_key: str | None = None
    today: date = field(default_factory=date.today)

    @classmethod
    def live(cls, use_cache: bool = True) -> "Services":
        return cls(Http(use_cache=use_cache), serpapi.api_key())

    @classmethod
    def demo(cls) -> "Services":
        return cls(FixtureHttp(*demo_fixtures()), "demo", DEMO_TODAY)

    @property
    def sample_data(self) -> bool:
        return self.http.sample_data

    @property
    def prices_available(self) -> bool:
        return bool(self.serpapi_key)


@dataclass
class TripRequest:
    origin: str
    destination: str
    start: date
    end: date
    adults: int = 2
    children: int = 0
    budget: float | None = None
    currency: str = "USD"
    interests: list[str] = field(default_factory=lambda: ["landmarks", "museums", "history"])
    pace: str = "balanced"
    style: str = "moderate"
    radius_km: float = 8.0
    cabin: str = "economy"
    nonstop_only: bool = False
    search_flights: bool = True
    search_hotels: bool = True
    rent_car: bool = False
    car_per_day: float | None = None
    litres_per_100km: float = 7.0
    fuel_price: float | None = None  # per litre, local currency
    food_per_day: float | None = None
    transport_per_day: float | None = None
    activities_per_day: float | None = None
    restaurants: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.start, str):
            self.start = date.fromisoformat(self.start)
        if isinstance(self.end, str):
            self.end = date.fromisoformat(self.end)
        if self.end < self.start:
            raise ValueError("The return date is before the departure date")
        if (self.end - self.start).days > 30:
            raise ValueError("Plans are limited to 31 days")
        if self.adults < 1 or self.children < 0:
            raise ValueError("At least one adult is needed")
        if self.pace not in PACES:
            raise ValueError(f"pace must be one of {', '.join(PACES)}")
        if self.style not in budget_mod.STYLES:
            raise ValueError(f"style must be one of {', '.join(budget_mod.STYLES)}")
        unknown = [i for i in self.interests if i not in places_mod.INTERESTS]
        if unknown:
            raise ValueError(f"Unknown interest(s) {', '.join(unknown)}. Choose from {', '.join(places_mod.INTERESTS)}")
        if self.budget is not None and self.budget <= 0:
            raise ValueError("The budget must be positive")
        self.currency = self.currency.upper()

    @property
    def travelers(self) -> int:
        return self.adults + self.children

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def nights(self) -> int:
        return max(0, (self.end - self.start).days)


@dataclass
class Stop:
    place: Place
    arrive: str
    leave: str
    travel_min: float
    mode: str  # walk, transit, car

    def to_dict(self) -> dict:
        return {"name": self.place.name, "category": self.place.category, "arrive": self.arrive, "leave": self.leave,
                "travel_min": round(self.travel_min), "mode": self.mode, "lat": self.place.lat, "lon": self.place.lon,
                "wikipedia": self.place.wikipedia, "description": self.place.description}


@dataclass
class DayPlan:
    date: str
    title: str
    capacity_h: float
    stops: list[Stop] = field(default_factory=list)
    route: routing.Route | None = None
    weather: weather_mod.DayWeather | None = None
    notes: list[str] = field(default_factory=list)
    lunch: str = ""

    def to_dict(self) -> dict:
        return {"date": self.date, "title": self.title, "capacity_h": self.capacity_h, "lunch": self.lunch,
                "stops": [s.to_dict() for s in self.stops], "notes": self.notes,
                "route": self.route.to_dict() if self.route else None,
                "weather": self.weather.__dict__ if self.weather else None}


@dataclass
class TripPlan:
    request: TripRequest
    origin: Location
    destination: Location
    origin_airports: list[Airport]
    destination_airports: list[Airport]
    weather: weather_mod.TripWeather | None = None
    places: list[Place] = field(default_factory=list)
    extras: list[Place] = field(default_factory=list)
    flights: serpapi.FlightSearch | None = None
    return_flights: serpapi.FlightSearch | None = None
    hotels: list[serpapi.Hotel] = field(default_factory=list)
    flight: serpapi.FlightOption | None = None
    return_flight: serpapi.FlightOption | None = None
    hotel: serpapi.Hotel | None = None
    days: list[DayPlan] = field(default_factory=list)
    transfer: routing.Route | None = None
    rental_links: dict[str, str] = field(default_factory=dict)
    rental_desks: list[serpapi.LocalPlace] = field(default_factory=list)
    driving: cars.DrivingCost | None = None
    restaurants: list[serpapi.LocalPlace] = field(default_factory=list)
    rates: currency.Rates | None = None
    local_currency: str | None = None
    budget: budget_mod.BudgetPlan | None = None
    warnings: list[str] = field(default_factory=list)
    sample_data: bool = False

    @property
    def base(self) -> tuple[float, float]:
        """Where each day starts and ends: the hotel if known, else the city centre."""
        if self.hotel and self.hotel.point:
            return self.hotel.point
        return self.destination.point

    def to_local(self, amount: float) -> float | None:
        if not self.rates or not self.local_currency or not self.rates.supports(self.local_currency):
            return None
        return self.rates.convert(amount, self.request.currency, self.local_currency)

    def to_dict(self) -> dict:
        r = self.request
        return {
            "request": {**r.__dict__, "start": r.start.isoformat(), "end": r.end.isoformat()},
            "origin": self.origin.__dict__, "destination": self.destination.__dict__,
            "origin_airports": [a.__dict__ for a in self.origin_airports],
            "destination_airports": [a.__dict__ for a in self.destination_airports],
            "weather": self.weather.to_dict() if self.weather else None,
            "flight": self.flight.to_dict() if self.flight else None,
            "return_flight": self.return_flight.to_dict() if self.return_flight else None,
            "hotel": self.hotel.to_dict() if self.hotel else None,
            "days": [d.to_dict() for d in self.days],
            "extras": [p.to_dict() for p in self.extras],
            "transfer": self.transfer.to_dict() if self.transfer else None,
            "rental_links": self.rental_links,
            "rental_desks": [d.to_dict() for d in self.rental_desks],
            "driving": self.driving.to_dict() if self.driving else None,
            "restaurants": [x.to_dict() for x in self.restaurants],
            "local_currency": self.local_currency,
            "budget": self.budget.to_dict() if self.budget else None,
            "warnings": self.warnings, "sample_data": self.sample_data,
        }


# -- helpers ---------------------------------------------------------------------------------
def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _hhmm(minutes: float) -> str:
    minutes = int(round(minutes))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _clock(timestamp: str) -> str:
    """'2026-12-15 07:55' -> '07:55'."""
    return timestamp.strip()[-5:] if timestamp else ""


def find_airports(http: Http, place: str) -> tuple[Location, list[Airport]]:
    """The place and the airports to fly from or to.

    An upper-case 3-letter IATA code ("CDG") selects that airport; the city it serves is
    geocoded for its time zone and, for a destination, its sights. Anything else ("Paris",
    "Paris, France") is geocoded and the nearest airports are found.
    """
    text = place.strip()
    if len(text) == 3 and text.isalpha() and text.isupper():
        ap = airports_mod.by_code(text)
        if ap:
            city = (ap.city or ap.name).split("(")[0].strip()
            try:
                for cand in geocode.search(http, city):
                    if haversine_km(cand.point, ap.point) < 150:
                        return cand, [ap]
            except ProviderError:
                pass
            return Location(city, ap.country, ap.country, "", ap.lat, ap.lon, "UTC"), [ap]
    loc = geocode.resolve(http, place)
    return loc, airports_mod.nearest(loc.lat, loc.lon)


# -- day capacity ----------------------------------------------------------------------------
def _date_of(timestamp: str | None) -> date | None:
    try:
        return date.fromisoformat(timestamp.strip()[:10]) if timestamp else None
    except ValueError:
        return None


def day_windows(req: TripRequest, arrival: str | None, departure: str | None,
                transfer_min: float) -> list[tuple[int, int]]:
    """(start, end) sightseeing window in minutes after midnight for each trip day.

    ``arrival`` and ``departure`` are local flight times like "2026-12-15 10:20". Days
    spent travelling (an overnight flight lands the next morning) get an empty window.
    """
    pace = PACES[req.pace]
    start = _minutes(pace["start"])
    end = min(start + int(pace["hours"] * 60) + pace["lunch"], _minutes(DAY_END) + (60 if req.pace == "packed" else 0))
    windows = [(start, end) for _ in range(req.days)]

    arr_day = _date_of(arrival)
    a_idx = (arr_day - req.start).days if arr_day else 0
    a_idx = min(max(a_idx, 0), req.days - 1)
    # After landing: the transfer plus an hour to check in or drop bags. Without a flight, assume 14:00.
    a_time = _minutes(_clock(arrival)) + transfer_min + 60 if arrival else _minutes("14:00")
    for i in range(a_idx):
        windows[i] = (0, 0)
    windows[a_idx] = (max(start, int(a_time)), end)

    if req.days > 1 or departure:
        dep_day = _date_of(departure)
        d_idx = (dep_day - req.start).days if dep_day else req.days - 1
        d_idx = min(max(d_idx, a_idx), req.days - 1)
        d_time = (_minutes(_clock(departure)) - AIRPORT_BEFORE_DEPARTURE_H * 60 - transfer_min) if departure else _minutes("12:00")
        windows[d_idx] = (windows[d_idx][0], min(windows[d_idx][1], int(d_time)))
        for i in range(d_idx + 1, req.days):
            windows[i] = (0, 0)
    return [(a, b) if b > a else (0, 0) for a, b in windows]


def stops_for_window(window: tuple[int, int], lunch: int) -> int:
    spans_lunch = window[0] <= _minutes("14:00") and window[1] >= _minutes("13:00")
    hours = (window[1] - window[0] - (lunch if spans_lunch else 0)) / 60
    if hours < 1.5:
        return 0
    return max(1, round(hours / HOURS_PER_STOP))


# -- scheduling ------------------------------------------------------------------------------
def _leg(km_walk: float, minutes_walk: float, rent_car: bool) -> tuple[float, str]:
    if km_walk <= WALK_MAX_KM:
        return minutes_walk, "walk"
    if rent_car:
        return km_walk / CAR_KMH * 60 + CAR_PARK, "car"
    return km_walk / TRANSIT_KMH * 60 + TRANSIT_WAIT, "transit"


def schedule(stops: list[Place], legs: list[tuple[float, float]], window: tuple[int, int], req: TripRequest
             ) -> tuple[list[Stop], str, int]:
    """Timed stops for one day. ``legs`` has one (km, walking minutes) entry per hop from the base.

    Returns the stops, the lunch slot and the minute the day ends (back at the base).
    Evening venues (opera, cabaret, theatre) are expected to be ordered last by the caller.
    """
    pace = PACES[req.pace]
    t = float(window[0])
    out: list[Stop] = []
    lunch_slot, lunch_done = "", window[1] < _minutes("13:00") or window[0] > _minutes("14:00")
    for place, (km, walk_min) in zip(stops, legs):
        travel, mode = _leg(km, walk_min, req.rent_car)
        t += travel
        visit = place.visit_hours * pace["visit"] * 60
        # Lunch at the first gap after 12:15, or before a long visit that would run past 14:30.
        if not lunch_done and (t >= _minutes("12:15") or (t >= _minutes("11:30") and t + visit > _minutes("14:30"))):
            lunch_slot = f"{_hhmm(t)} to {_hhmm(t + pace['lunch'])}"
            t += pace["lunch"]
            lunch_done = True
        out.append(Stop(place, _hhmm(t), _hhmm(t + visit), travel, mode))
        t += visit
    if len(legs) > len(stops):  # the hop back to the base
        km, walk_min = legs[len(stops)]
        t += _leg(km, walk_min, req.rent_car)[0]
    return out, lunch_slot, int(t)


def _straight_legs(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    est = routing.estimate(points, "foot")
    return est.legs


def _evening_last(order: list[Place]) -> list[Place]:
    day = [p for p in order if p.category != "entertainment"]
    evening = [p for p in order if p.category == "entertainment"]
    return day + evening


def _travel_notes(plan: TripPlan, d: date) -> list[str]:
    req, notes = plan.request, []
    out, back = plan.flight, plan.return_flight
    if out:
        if d == _date_of(out.depart):
            notes.append(f"Fly {out.legs[0].origin} {_clock(out.depart)} ({out.airlines} {out.legs[0].number})")
        if d == _date_of(out.arrive):
            notes.append(f"Land {out.legs[-1].destination} {_clock(out.arrive)}, then to the hotel")
    elif d == req.start:
        notes.append("Arrival day (no flight chosen: sightseeing assumed from 14:00)")
    if back:
        if d == _date_of(back.depart):
            notes.append(f"Fly home {back.legs[0].origin} {_clock(back.depart)} ({back.airlines} {back.legs[0].number}); "
                         f"be at the airport by {_hhmm(_minutes(_clock(back.depart)) - AIRPORT_BEFORE_DEPARTURE_H * 60)}")
    elif d == req.end and req.days > 1:
        notes.append("Departure day (no return flight chosen: sightseeing until 12:00)")
    return notes


def _arrange(stops: list[Place], base: tuple[float, float]) -> list[Place]:
    pts = [base] + [p.point for p in stops]
    order = order_stops(distance_matrix(pts), start=0, round_trip=True)
    return _evening_last([stops[j - 1] for j in order])


def _finish(stops: list[Place], base: tuple[float, float], window: tuple[int, int], req: TripRequest) -> int:
    legs = _straight_legs([base] + [p.point for p in stops] + [base])
    return schedule(stops, legs, window, req)[2]


def plan_days(plan: TripPlan, http: Http, windows: list[tuple[int, int]], picks: list[Place],
              pool: list[Place]) -> None:
    """Fill ``plan.days`` with ``picks``.

    ``pool`` holds the other ranked places: a day with spare time takes one that is close
    to its stops, and picks that do not fit go back into it. What is left is "more to see".
    """
    req = plan.request
    pace = PACES[req.pace]
    capacity = [stops_for_window(w, pace["lunch"]) for w in windows]
    usable = [i for i, c in enumerate(capacity) if c > 0]
    pool.extend(picks[sum(capacity):])
    pool.sort(key=lambda p: (-p.score, p.name))
    picks = picks[:sum(capacity)]
    groups: dict[int, list[Place]] = {i: [] for i in range(req.days)}
    if usable and picks:
        sizes = [capacity[i] for i in usable]
        clusters = balanced_clusters([p.point for p in picks], sizes=sizes)
        # Match clusters to days. Clusters were built with each day's capacity, so only days
        # with equal capacity may swap; among those, wetter days take more indoor sights.
        def wetness(i: int) -> float:
            w = plan.weather.for_day((req.start + timedelta(days=i)).isoformat()) if plan.weather else None
            return 1.0 if (w and w.wet) else 0.0

        best, best_score = list(range(len(usable))), -math.inf
        perms = itertools.permutations(range(len(usable))) if len(usable) <= 7 else [tuple(range(len(usable)))]
        for perm in perms:
            if any(len(clusters[c]) > sizes[slot] for slot, c in enumerate(perm)):
                continue
            score = sum(wetness(usable[slot]) * sum(picks[j].indoor for j in clusters[c]) for slot, c in enumerate(perm))
            # Prefer keeping the original slot order on ties (stable, deterministic).
            score -= 1e-6 * sum(abs(slot - c) for slot, c in enumerate(perm))
            if score > best_score:
                best, best_score = list(perm), score
        for slot, c in enumerate(best):
            groups[usable[slot]] = [picks[j] for j in clusters[c]]

    base = plan.base
    plan.days = []
    for i in range(req.days):
        d = req.start + timedelta(days=i)
        day = DayPlan(d.isoformat(), d.strftime("%a %d %b"), round((windows[i][1] - windows[i][0]) / 60, 1),
                      weather=plan.weather.for_day(d.isoformat()) if plan.weather else None)
        stops = groups[i]
        if stops:
            ordered = _arrange(stops, base)
            # Trim and top up with straight-line estimates, so the routing service is asked once a day.
            while len(ordered) > 1 and _finish(ordered, base, windows[i], req) > windows[i][1] + 30:
                drop = min(ordered, key=lambda p: p.score)
                ordered.remove(drop)
                pool.append(drop)  # may still fit a later day
                pool.sort(key=lambda p: (-p.score, p.name))
            for _ in range(2):
                if not pool or windows[i][1] - _finish(ordered, base, windows[i], req) < 60:
                    break
                here = centroid([p.point for p in ordered])
                near = [p for p in pool if haversine_km(here, p.point) <= FILL_RADIUS_KM]
                added = False
                for cand in near:
                    trial = _arrange(ordered + [cand], base)
                    if _finish(trial, base, windows[i], req) <= windows[i][1] + 15:
                        ordered = trial
                        pool.remove(cand)
                        added = True
                        break
                if not added:
                    break
            route = routing.route(http, [base] + [p.point for p in ordered] + [base], "foot")
            day.route = route
            day.stops, day.lunch, _ = schedule(ordered, route.legs, windows[i], req)
            if route.estimated:
                day.notes.append("Travel times are straight-line estimates (routing service unavailable).")
        day.notes[:0] = _travel_notes(plan, d)
        if day.weather and day.weather.wet and day.stops:
            day.notes.append("Rain likely: indoor sights were given to this day where possible.")
        plan.days.append(day)


# -- the whole plan --------------------------------------------------------------------------
def build_plan(req: TripRequest, services: Services | None = None, fetch_return: bool = True,
               flight_choice: int | None = None, hotel_choice: str | None = None) -> TripPlan:
    """Plan the whole trip. ``flight_choice`` (index into the outbound options) and
    ``hotel_choice`` (hotel name) override the automatic choice, e.g. when picked in the app."""
    s = services or Services.live()
    http = s.http
    origin, origin_airports = find_airports(http, req.origin)
    destination, dest_airports = find_airports(http, req.destination)
    plan = TripPlan(req, origin, destination, origin_airports, dest_airports, sample_data=s.sample_data)

    def warn(message: str) -> None:
        if message not in plan.warnings:
            plan.warnings.append(message)

    if haversine_km(origin.point, destination.point) < 100:
        warn("Origin and destination are less than 100 km apart; flights are probably not needed.")

    # Exchange rates and the local currency.
    try:
        plan.rates = currency.latest(http, req.currency)
    except ProviderError as err:
        warn(f"Exchange rates unavailable: {err}")
    plan.local_currency = currency.currency_for(destination.country_code)
    usd_rate = 1.0
    if plan.rates and req.currency != "USD":
        try:
            usd_rate = plan.rates.convert(1.0, "USD", req.currency)
        except ProviderError:
            warn(f"No USD rate for {req.currency}; daily allowances are in USD amounts.")

    # Weather.
    try:
        plan.weather = weather_mod.trip_weather(http, destination.lat, destination.lon, req.start, req.end, s.today)
    except ProviderError as err:
        warn(f"Weather unavailable: {err}")

    # Famous places.
    try:
        found = places_mod.famous_places(http, destination.lat, destination.lon, req.radius_km)
        plan.places = places_mod.rank(found, req.interests)
    except ProviderError as err:
        warn(f"Famous places unavailable: {err}")

    # Flights.
    if req.search_flights and origin_airports and dest_airports:
        try:
            plan.flights = serpapi.search_flights(
                http, [a.iata for a in origin_airports], [a.iata for a in dest_airports], req.start.isoformat(),
                req.end.isoformat() if req.nights else None, req.adults, req.children, req.cabin, req.currency,
                req.nonstop_only, key=s.serpapi_key)
            if not plan.flights.options:
                warn("Google Flights returned no options for these airports and dates.")
        except ProviderError as err:
            warn(str(err))

    # Most long-haul trips land the next day: book the hotel from the usual arrival date.
    check_in = req.start
    if plan.flights and plan.flights.options:
        arrivals = sorted(d for d in (_date_of(o.arrive) for o in plan.flights.options) if d)
        if arrivals:
            check_in = min(max(arrivals[len(arrivals) // 2], req.start), req.end)
    nights = (req.end - check_in).days

    # Hotels.
    if req.search_hotels and nights:
        try:
            plan.hotels = serpapi.search_hotels(
                http, f"{destination.name}, {destination.country}".strip(", "), check_in.isoformat(),
                req.end.isoformat(), req.adults, req.children, req.currency, key=s.serpapi_key)
        except ProviderError as err:
            warn(str(err))

    # The top sights for these interests mark where a hotel is most convenient.
    core = places_mod.select(plan.places, 12, req.interests) if plan.places else []
    sights_center = centroid([p.point for p in core]) if core else destination.point

    allowances = budget_mod.daily_allowances(req.style, usd_rate, {
        "food": req.food_per_day, "local_transport": req.transport_per_day, "activities": req.activities_per_day})
    flight_pool = plan.flights.options if plan.flights else []
    if flight_choice is not None and 0 <= flight_choice < len(flight_pool):
        flight_pool = [flight_pool[flight_choice]]
    hotel_pool = [h for h in plan.hotels if h.name == hotel_choice] or plan.hotels
    plan.budget = budget_mod.build(
        req.budget, req.currency, req.travelers, nights + 1, nights, req.style, allowances,
        flight_pool, hotel_pool, sights_center,
        car_per_day=req.car_per_day if req.rent_car else None, round_trip=bool(req.nights))
    if flight_choice is not None or hotel_choice:
        plan.budget.info.append("Flight or hotel picked by you rather than by the optimizer.")
    if plan.budget.choice:
        plan.flight = plan.budget.choice.flight
        plan.hotel = plan.budget.choice.hotel
    if plan.flight and _date_of(plan.flight.arrive) and _date_of(plan.flight.arrive) != check_in and plan.hotel:
        warn(f"The chosen flight lands on {_date_of(plan.flight.arrive)}, but the hotel is priced from {check_in}.")

    # Return flight options for the chosen outbound (one more search).
    if fetch_return and plan.flight and plan.flight.departure_token and plan.flights:
        try:
            plan.return_flights = serpapi.return_flights(http, plan.flights, plan.flight.departure_token, key=s.serpapi_key)
            if plan.return_flights.options:
                plan.return_flight = min(plan.return_flights.options, key=lambda o: (not o.best, o.total_minutes))
        except ProviderError as err:
            warn(f"Return flights: {err}")

    # Airport transfer: arrival airport to the hotel (or the centre).
    arrival_airport = airports_mod.by_code(plan.flight.legs[-1].destination) if plan.flight else None
    arrival_airport = arrival_airport or (dest_airports[0] if dest_airports else None)
    transfer_min = 60.0
    if arrival_airport and haversine_km(arrival_airport.point, plan.base) > 1:
        plan.transfer = routing.route(http, [arrival_airport.point, plan.base], "car")
        transfer_min = plan.transfer.duration_min

    # Days.
    pace = PACES[req.pace]
    windows = day_windows(req, plan.flight.arrive if plan.flight else None,
                          plan.return_flight.depart if plan.return_flight else None, transfer_min)
    wanted = sum(stops_for_window(w, pace["lunch"]) for w in windows)
    picks = places_mod.select(plan.places, wanted, req.interests) if plan.places else []
    picked = {p.qid for p in picks}
    pool = [p for p in plan.places if p.qid not in picked]
    plan_days(plan, http, windows, picks, pool)
    plan.extras = pool[:8]

    # Getting around by car.
    if req.rent_car and arrival_airport:
        plan.rental_links = cars.rental_links(arrival_airport.iata, destination.name, check_in.isoformat(), req.end.isoformat())
        try:
            plan.rental_desks = serpapi.search_local(http, f"car rental near {arrival_airport.iata} airport",
                                                     arrival_airport.lat, arrival_airport.lon, 14, key=s.serpapi_key)
        except ProviderError as err:
            if str(err) != serpapi.NO_KEY:
                warn(f"Rental desks: {err}")
        km = plan.transfer.distance_km * 2 if plan.transfer else 0.0
        km += sum(leg[0] for d in plan.days if d.route for leg, st in zip(d.route.legs, d.stops) if st.mode == "car")
        plan.driving = cars.driving_cost(km, req.litres_per_100km, req.fuel_price, plan.local_currency or "")
        if plan.driving.fuel_cost is not None and plan.rates and plan.local_currency and plan.rates.supports(plan.local_currency):
            fuel_home = plan.rates.convert(plan.driving.fuel_cost, plan.local_currency, req.currency)
            plan.budget.add_daily(budget_mod.BudgetLine("Fuel", fuel_home, f"{km:,.0f} km of routed driving"))

    # Restaurants near the hotel.
    if req.restaurants:
        try:
            lat, lon = plan.base
            plan.restaurants = serpapi.search_local(http, "restaurants", lat, lon, 15, key=s.serpapi_key)
        except ProviderError as err:
            if str(err) != serpapi.NO_KEY:
                warn(f"Restaurants: {err}")
    return plan
