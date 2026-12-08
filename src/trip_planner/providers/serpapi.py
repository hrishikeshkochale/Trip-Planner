"""Live flights, hotels and local businesses from Google, through SerpApi.

SerpApi's free plan gives 250 searches a month; a full trip plan uses three or
four (flights, hotels, restaurants, car rental desks), and repeated plans are
served from the local cache. Set ``SERPAPI_API_KEY`` to enable it.

Prices are whatever Google shows for the search: flight prices are for the whole
party (round trip when a return date is given) and hotel prices are per room.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field

from ..http import Http, ProviderError

URL = "https://serpapi.com/search.json"
CLASSES = {"economy": 1, "premium economy": 2, "business": 3, "first": 4}
NO_KEY = ("Live flight and hotel prices need a SerpApi key (free plan: 250 searches a month at "
          "https://serpapi.com). Set SERPAPI_API_KEY, or use demo mode to try the app.")


def api_key() -> str | None:
    return os.environ.get("SERPAPI_API_KEY") or os.environ.get("SERPAPI_KEY")


def _search(http: Http, key: str | None, params: dict, ttl: float) -> dict:
    if not key and not getattr(http, "entries", None):
        raise ProviderError(NO_KEY)
    data = http.get_json(URL, {**params, "api_key": key or "offline"}, ttl=ttl)
    if data.get("error"):
        raise ProviderError(f"SerpApi: {data['error']}")
    return data


# -- flights ---------------------------------------------------------------------------------
@dataclass
class FlightLeg:
    airline: str
    number: str
    origin: str
    destination: str
    depart: str
    arrive: str
    minutes: int
    aircraft: str = ""
    legroom: str = ""


@dataclass
class FlightOption:
    price: float
    total_minutes: int
    legs: list[FlightLeg]
    layovers: list[dict] = field(default_factory=list)
    best: bool = False
    co2_kg: float | None = None
    co2_vs_typical_pct: int | None = None
    departure_token: str = ""
    booking_token: str = ""

    @property
    def stops(self) -> int:
        return max(0, len(self.legs) - 1)

    @property
    def airlines(self) -> str:
        return ", ".join(dict.fromkeys(leg.airline for leg in self.legs))

    @property
    def route(self) -> str:
        return " > ".join([self.legs[0].origin] + [leg.destination for leg in self.legs]) if self.legs else ""

    @property
    def depart(self) -> str:
        return self.legs[0].depart if self.legs else ""

    @property
    def arrive(self) -> str:
        return self.legs[-1].arrive if self.legs else ""

    @property
    def duration(self) -> str:
        return f"{self.total_minutes // 60}h {self.total_minutes % 60:02d}m"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(stops=self.stops, airlines=self.airlines, route=self.route, duration=self.duration)
        return d


@dataclass
class FlightSearch:
    options: list[FlightOption]
    lowest_price: float | None = None
    price_level: str = ""
    typical_range: tuple[float, float] | None = None
    google_flights_url: str = ""
    params: dict = field(default_factory=dict)


def _parse_option(raw: dict, best: bool) -> FlightOption:
    legs = [FlightLeg(
        airline=f.get("airline", ""), number=f.get("flight_number", ""),
        origin=f.get("departure_airport", {}).get("id", ""), destination=f.get("arrival_airport", {}).get("id", ""),
        depart=f.get("departure_airport", {}).get("time", ""), arrive=f.get("arrival_airport", {}).get("time", ""),
        minutes=int(f.get("duration") or 0), aircraft=f.get("airplane", ""), legroom=f.get("legroom", ""),
    ) for f in raw.get("flights", [])]
    co2 = raw.get("carbon_emissions") or {}
    return FlightOption(
        price=float(raw.get("price") or 0), total_minutes=int(raw.get("total_duration") or sum(l.minutes for l in legs)),
        legs=legs, layovers=[{"airport": l.get("id", ""), "minutes": l.get("duration", 0), "overnight": bool(l.get("overnight"))}
                             for l in raw.get("layovers", [])],
        best=best, co2_kg=round(co2["this_flight"] / 1000) if co2.get("this_flight") else None,
        co2_vs_typical_pct=co2.get("difference_percent"),
        departure_token=raw.get("departure_token", ""), booking_token=raw.get("booking_token", ""),
    )


def _parse_flights(data: dict, params: dict) -> FlightSearch:
    options = [_parse_option(r, True) for r in data.get("best_flights", [])]
    options += [_parse_option(r, False) for r in data.get("other_flights", [])]
    options = [o for o in options if o.price > 0 and o.legs]  # Google sometimes omits a price
    insights = data.get("price_insights") or {}
    rng = insights.get("typical_price_range")
    return FlightSearch(options, insights.get("lowest_price"), insights.get("price_level", ""),
                        tuple(rng) if rng else None, data.get("search_metadata", {}).get("google_flights_url", ""), params)


def search_flights(http: Http, origin_codes: list[str], destination_codes: list[str], outbound: str,
                   return_date: str | None = None, adults: int = 1, children: int = 0, cabin: str = "economy",
                   currency: str = "USD", nonstop_only: bool = False, max_price: int | None = None,
                   key: str | None = None) -> FlightSearch:
    params = {
        "engine": "google_flights", "departure_id": ",".join(origin_codes), "arrival_id": ",".join(destination_codes),
        "outbound_date": outbound, "type": 1 if return_date else 2, "travel_class": CLASSES.get(cabin, 1),
        "adults": adults, "currency": currency.upper(), "hl": "en", "gl": "us",
    }
    if return_date:
        params["return_date"] = return_date
    if children:
        params["children"] = children
    if nonstop_only:
        params["stops"] = 1
    if max_price:
        params["max_price"] = max_price
    data = _search(http, key if key is not None else api_key(), params, ttl=6 * 3600)
    return _parse_flights(data, params)


def return_flights(http: Http, search: FlightSearch, departure_token: str, key: str | None = None) -> FlightSearch:
    """Return-leg options that pair with a chosen outbound flight (one more search)."""
    params = {**search.params, "departure_token": departure_token}
    data = _search(http, key if key is not None else api_key(), params, ttl=6 * 3600)
    return _parse_flights(data, params)


# -- hotels ----------------------------------------------------------------------------------
@dataclass
class Hotel:
    name: str
    kind: str
    lat: float | None
    lon: float | None
    nightly: float | None
    total: float | None
    rating: float | None = None
    reviews: int = 0
    stars: int | None = None
    amenities: list[str] = field(default_factory=list)
    free_cancellation: bool = False
    nearby: list[str] = field(default_factory=list)
    link: str = ""
    image: str = ""
    property_token: str = ""

    @property
    def point(self) -> tuple[float, float] | None:
        return (self.lat, self.lon) if self.lat is not None and self.lon is not None else None

    def to_dict(self) -> dict:
        return asdict(self)


def _parse_hotel(p: dict) -> Hotel:
    gps = p.get("gps_coordinates") or {}
    nightly = (p.get("rate_per_night") or {}).get("extracted_lowest")
    total = (p.get("total_rate") or {}).get("extracted_lowest")
    images = p.get("images") or []
    return Hotel(
        name=p.get("name", ""), kind=p.get("type", "hotel"), lat=gps.get("latitude"), lon=gps.get("longitude"),
        nightly=float(nightly) if nightly is not None else None, total=float(total) if total is not None else None,
        rating=p.get("overall_rating"), reviews=int(p.get("reviews") or 0), stars=p.get("extracted_hotel_class"),
        amenities=list(p.get("amenities") or [])[:8],
        free_cancellation=any(x.get("free_cancellation") for x in p.get("prices") or []),
        nearby=[f"{n.get('name')} ({n['transportations'][0]['duration']} {n['transportations'][0]['type'].lower()})"
                if n.get("transportations") else n.get("name", "") for n in (p.get("nearby_places") or [])[:3]],
        link=p.get("link", ""), image=images[0].get("thumbnail", "") if images else "",
        property_token=p.get("property_token", ""),
    )


def search_hotels(http: Http, query: str, check_in: str, check_out: str, adults: int = 2, children: int = 0,
                  currency: str = "USD", min_price: int | None = None, max_price: int | None = None,
                  min_stars: int | None = None, min_rating: float | None = None, free_cancellation: bool = False,
                  sort: str = "relevance", key: str | None = None) -> list[Hotel]:
    params = {"engine": "google_hotels", "q": query, "check_in_date": check_in, "check_out_date": check_out,
              "adults": adults, "currency": currency.upper(), "hl": "en", "gl": "us"}
    if children:
        params["children"] = children
    if min_price:
        params["min_price"] = min_price
    if max_price:
        params["max_price"] = max_price
    if min_stars:
        params["hotel_class"] = ",".join(str(s) for s in range(max(2, min_stars), 6))
    if min_rating:
        params["rating"] = 9 if min_rating >= 4.5 else 8 if min_rating >= 4.0 else 7
    if free_cancellation:
        params["free_cancellation"] = "true"
    if sort in ("price", "rating", "reviews"):
        params["sort_by"] = {"price": 3, "rating": 8, "reviews": 13}[sort]
    data = _search(http, key if key is not None else api_key(), params, ttl=6 * 3600)
    hotels = [_parse_hotel(p) for p in data.get("properties", [])]
    return [h for h in hotels if h.nightly is not None]


# -- local businesses (restaurants, car rental desks) ----------------------------------------
@dataclass
class LocalPlace:
    name: str
    kind: str
    lat: float | None
    lon: float | None
    rating: float | None = None
    reviews: int = 0
    price: str = ""
    address: str = ""
    hours: str = ""
    website: str = ""
    phone: str = ""

    @property
    def price_range(self) -> tuple[float, float] | None:
        """Google price ranges such as €20 to 30 (written with a dash) as numbers, in local currency."""
        nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", self.price)]
        if len(nums) >= 2:
            return (nums[0], nums[1])
        if len(nums) == 1:
            return (nums[0], nums[0])
        return None

    def to_dict(self) -> dict:
        return asdict(self)


def search_local(http: Http, query: str, lat: float, lon: float, zoom: int = 14, key: str | None = None) -> list[LocalPlace]:
    params = {"engine": "google_maps", "type": "search", "q": query, "ll": f"@{lat:.6f},{lon:.6f},{zoom}z", "hl": "en"}
    data = _search(http, key if key is not None else api_key(), params, ttl=7 * 86400)
    out = []
    for r in data.get("local_results", []):
        gps = r.get("gps_coordinates") or {}
        out.append(LocalPlace(r.get("title", ""), r.get("type", ""), gps.get("latitude"), gps.get("longitude"),
                              r.get("rating"), int(r.get("reviews") or 0), r.get("price", ""), r.get("address", ""),
                              r.get("open_state", ""), r.get("website", ""), r.get("phone", "")))
    return out
