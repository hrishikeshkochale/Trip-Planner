"""Ask Claude to plan a trip in plain language, using the planner's own tools.

Claude gets the same functions the app uses (plan a full trip, search flights or
hotels, find famous places, check the weather, convert money, price a drive) and
decides which to call. Every number in its answer therefore comes from a tool
result, not from the model's memory.

Requires the optional ``anthropic`` package and ``ANTHROPIC_API_KEY``. The model can
be changed with ``TRIP_PLANNER_MODEL``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from . import exports
from .http import ProviderError
from .planner import Services, TripPlan, TripRequest, build_plan, find_airports
from .providers import cars, currency, geocode, places as places_mod, routing, serpapi, weather as weather_mod

DEFAULT_MODEL = os.environ.get("TRIP_PLANNER_MODEL", "claude-sonnet-5-5")
MAX_TURNS = 8

SYSTEM = """You are a careful travel planner inside the trip-planner app. Today is {today}.
Use the tools for every fact about prices, flights, hotels, places, weather, distances and
exchange rates; never estimate those from memory. If a tool says data is a sample or
unavailable, say so plainly. When the traveller leaves out something you need (where they
start, dates, budget), make a sensible assumption, state it in one line, and go ahead; ask
only if the answer would change everything. Prefer plan_trip for a whole trip, and the
smaller tools for follow-up questions. Keep answers short and practical: the chosen flight
and hotel with prices, the budget verdict, then the days. Use plain hyphens, never long dashes."""

INTERESTS = list(places_mod.INTERESTS)

TOOLS: list[dict] = [
    {"name": "plan_trip",
     "description": "Build a complete trip plan: flights, hotel, day-by-day itinerary of famous places with walking "
                    "routes, weather, airport transfer, car rental options and a budget check.",
     "input_schema": {"type": "object", "properties": {
         "origin": {"type": "string", "description": "Departure city, or an upper-case IATA airport code"},
         "destination": {"type": "string", "description": "Destination city, optionally with country"},
         "start": {"type": "string", "description": "Departure date YYYY-MM-DD"},
         "end": {"type": "string", "description": "Return date YYYY-MM-DD"},
         "adults": {"type": "integer", "minimum": 1, "default": 2},
         "children": {"type": "integer", "minimum": 0, "default": 0},
         "budget": {"type": "number", "description": "Total budget for the whole party, in currency"},
         "currency": {"type": "string", "default": "USD"},
         "interests": {"type": "array", "items": {"type": "string", "enum": INTERESTS}},
         "pace": {"type": "string", "enum": ["relaxed", "balanced", "packed"], "default": "balanced"},
         "style": {"type": "string", "enum": ["budget", "moderate", "luxury"], "default": "moderate"},
         "rent_car": {"type": "boolean", "default": False},
         "nonstop_only": {"type": "boolean", "default": False},
     }, "required": ["origin", "destination", "start", "end"]}},
    {"name": "search_flights",
     "description": "Live flight options between two cities or airports (prices for the whole party).",
     "input_schema": {"type": "object", "properties": {
         "origin": {"type": "string"}, "destination": {"type": "string"},
         "depart": {"type": "string", "description": "YYYY-MM-DD"},
         "return_date": {"type": "string", "description": "YYYY-MM-DD, omit for one way"},
         "adults": {"type": "integer", "minimum": 1, "default": 1},
         "cabin": {"type": "string", "enum": list(serpapi.CLASSES), "default": "economy"},
         "nonstop_only": {"type": "boolean", "default": False},
         "currency": {"type": "string", "default": "USD"}},
         "required": ["origin", "destination", "depart"]}},
    {"name": "search_hotels",
     "description": "Live hotel options and prices for a destination and dates.",
     "input_schema": {"type": "object", "properties": {
         "destination": {"type": "string"}, "check_in": {"type": "string"}, "check_out": {"type": "string"},
         "adults": {"type": "integer", "minimum": 1, "default": 2},
         "max_price": {"type": "integer", "description": "Maximum price per night"},
         "min_rating": {"type": "number"}, "currency": {"type": "string", "default": "USD"},
         "sort": {"type": "string", "enum": ["relevance", "price", "rating", "reviews"], "default": "relevance"}},
         "required": ["destination", "check_in", "check_out"]}},
    {"name": "find_places",
     "description": "The most famous places to visit near a destination, ranked by fame and interests.",
     "input_schema": {"type": "object", "properties": {
         "destination": {"type": "string"},
         "interests": {"type": "array", "items": {"type": "string", "enum": INTERESTS}},
         "radius_km": {"type": "number", "default": 8}, "limit": {"type": "integer", "default": 12}},
         "required": ["destination"]}},
    {"name": "get_weather",
     "description": "Daily forecast for dates within 16 days, otherwise typical weather from recent years.",
     "input_schema": {"type": "object", "properties": {
         "destination": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}},
         "required": ["destination", "start", "end"]}},
    {"name": "convert_currency",
     "description": "Convert an amount between currencies at today's ECB reference rate.",
     "input_schema": {"type": "object", "properties": {
         "amount": {"type": "number"}, "from_currency": {"type": "string"}, "to_currency": {"type": "string"}},
         "required": ["amount", "from_currency", "to_currency"]}},
    {"name": "drive",
     "description": "Road distance and driving time between two places, with fuel needed and its cost if a fuel "
                    "price is given. Use for road trips and day trips by car.",
     "input_schema": {"type": "object", "properties": {
         "origin": {"type": "string"}, "destination": {"type": "string"},
         "litres_per_100km": {"type": "number", "default": 7.0},
         "fuel_price": {"type": "number", "description": "Price per litre in local currency"}},
         "required": ["origin", "destination"]}},
]


def _summary(plan: TripPlan) -> dict:
    """What Claude needs to answer, without the bulk of the full plan."""
    b = plan.budget
    return {
        "sample_data": plan.sample_data,
        "warnings": plan.warnings,
        "destination": plan.destination.label,
        "flight": plan.flight.to_dict() if plan.flight else None,
        "return_flight": plan.return_flight.to_dict() if plan.return_flight else None,
        "hotel": {k: v for k, v in plan.hotel.to_dict().items() if k in ("name", "nightly", "total", "rating", "stars", "free_cancellation")} if plan.hotel else None,
        "budget": b.to_dict() if b else None,
        "days": [{"date": d.date, "notes": d.notes, "lunch": d.lunch,
                  "weather": f"{d.weather.summary} {d.weather.t_min}-{d.weather.t_max}C" if d.weather else None,
                  "stops": [f"{s.arrive}-{s.leave} {s.place.name} ({s.mode} {s.travel_min:.0f} min)" for s in d.stops]}
                 for d in plan.days],
        "more_to_see": [p.name for p in plan.extras],
        "transfer_min": round(plan.transfer.duration_min) if plan.transfer else None,
        "rental_links": plan.rental_links,
        "restaurants": [f"{r.name} ({r.rating}, {r.price})" for r in plan.restaurants[:5]],
    }


@dataclass
class TripAgent:
    services: Services
    client: Any = None
    model: str = DEFAULT_MODEL
    messages: list[dict] = field(default_factory=list)
    plan: TripPlan | None = None  # the last full plan, for export
    log: list[tuple[str, dict]] = field(default_factory=list)  # tool calls made

    def __post_init__(self) -> None:
        if self.client is None:
            try:
                import anthropic
            except ImportError as err:  # pragma: no cover - depends on the environment
                raise RuntimeError("Install the AI extra: pip install 'trip-planner[ai]'") from err
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise RuntimeError("Set ANTHROPIC_API_KEY to use the AI planner")
            self.client = anthropic.Anthropic()

    # -- tools ------------------------------------------------------------------------------
    def _tools(self) -> dict[str, Callable[..., Any]]:
        http, key = self.services.http, self.services.serpapi_key

        def plan_trip(**kw):
            self.plan = build_plan(TripRequest(**kw), self.services)
            return _summary(self.plan)

        def search_flights(origin, destination, depart, return_date=None, adults=1, cabin="economy",
                           nonstop_only=False, currency="USD"):
            _, a = find_airports(http, origin)
            _, b = find_airports(http, destination)
            res = serpapi.search_flights(http, [x.iata for x in a], [x.iata for x in b], depart, return_date, adults,
                                         0, cabin, currency, nonstop_only, key=key)
            opts = sorted(res.options, key=lambda o: o.price)[:6]
            return {"sample_data": http.sample_data, "price_level": res.price_level, "lowest_price": res.lowest_price,
                    "options": [{"price": o.price, "route": o.route, "depart": o.depart, "arrive": o.arrive,
                                 "duration": o.duration, "stops": o.stops, "airlines": o.airlines} for o in opts]}

        def search_hotels(destination, check_in, check_out, adults=2, max_price=None, min_rating=None,
                          currency="USD", sort="relevance"):
            loc = geocode.resolve(http, destination)
            hotels = serpapi.search_hotels(http, f"{loc.name}, {loc.country}", check_in, check_out, adults, 0, currency,
                                           max_price=max_price, min_rating=min_rating, sort=sort, key=key)
            return {"sample_data": http.sample_data,
                    "hotels": [{"name": h.name, "nightly": h.nightly, "total": h.total, "rating": h.rating,
                                "reviews": h.reviews, "stars": h.stars, "free_cancellation": h.free_cancellation}
                               for h in hotels[:8]]}

        def find_places(destination, interests=None, radius_km=8, limit=12):
            loc = geocode.resolve(http, destination)
            ranked = places_mod.rank(places_mod.famous_places(http, loc.lat, loc.lon, radius_km), interests)
            picks = places_mod.select(ranked, limit, interests)
            return [{"name": p.name, "category": p.category, "description": p.description,
                     "distance_km": p.distance_km, "wikipedia": p.wikipedia} for p in picks]

        def get_weather(destination, start, end):
            loc = geocode.resolve(http, destination)
            w = weather_mod.trip_weather(http, loc.lat, loc.lon, date.fromisoformat(start), date.fromisoformat(end),
                                         self.services.today)
            return w.to_dict()

        def convert_currency(amount, from_currency, to_currency):
            rates = currency.latest(http, from_currency)
            return {"amount": round(rates.convert(amount, from_currency, to_currency), 2), "currency": to_currency.upper(),
                    "rate_date": rates.date}

        def drive(origin, destination, litres_per_100km=7.0, fuel_price=None):
            a, b = geocode.resolve(http, origin), geocode.resolve(http, destination)
            r = routing.route(http, [a.point, b.point], "car")
            cost = cars.driving_cost(r.distance_km, litres_per_100km, fuel_price,
                                     currency.currency_for(b.country_code) or "")
            return {"from": a.label, "to": b.label, **r.to_dict(), **cost.to_dict()}

        return {"plan_trip": plan_trip, "search_flights": search_flights, "search_hotels": search_hotels,
                "find_places": find_places, "get_weather": get_weather, "convert_currency": convert_currency,
                "drive": drive}

    def run_tool(self, name: str, args: dict) -> str:
        self.log.append((name, args))
        fn = self._tools().get(name)
        if fn is None:
            return json.dumps({"error": f"unknown tool {name}"})
        try:
            result = fn(**args)
        except (ProviderError, ValueError, TypeError) as err:
            return json.dumps({"error": str(err)})
        return exports.clean(json.dumps(result, ensure_ascii=False, default=str))

    # -- conversation -----------------------------------------------------------------------
    def ask(self, text: str) -> str:
        self.messages.append({"role": "user", "content": text})
        system = SYSTEM.format(today=self.services.today.isoformat())
        for _ in range(MAX_TURNS):
            resp = self.client.messages.create(model=self.model, max_tokens=2500, system=system,
                                               tools=TOOLS, messages=self.messages)
            content = [c for c in (_block(b) for b in resp.content) if c]
            self.messages.append({"role": "assistant", "content": content})
            calls = [b for b in content if b["type"] == "tool_use"]
            if resp.stop_reason != "tool_use" or not calls:
                return exports.clean("\n".join(b["text"] for b in content if b["type"] == "text").strip())
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": c["id"], "content": self.run_tool(c["name"], c["input"])}
                for c in calls]})
        return "I could not finish within the step limit. Try a narrower question."


def _block(b: Any) -> dict | None:
    """SDK content block to a plain dict that can be sent back; other block types are dropped."""
    kind = getattr(b, "type", None) or b["type"]
    get = (lambda k: getattr(b, k)) if not isinstance(b, dict) else (lambda k: b[k])
    if kind == "text":
        return {"type": "text", "text": get("text")}
    if kind == "tool_use":
        return {"type": "tool_use", "id": get("id"), "name": get("name"), "input": get("input")}
    return None
