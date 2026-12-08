"""Car rental: search links and the real cost of driving.

Rental companies do not offer a free quote API, so the planner does not invent
rental prices. Instead it gives prefilled search links for the arrival airport and
dates, lists rental desks near the airport (via SerpApi Google Maps, when a key is
set), and works out fuel or charging cost from the actual routed driving distance.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote_plus


def rental_links(airport_code: str, city: str, pickup: str, dropoff: str) -> dict[str, str]:
    query = f"car rental {airport_code} airport {pickup} to {dropoff}"
    return {
        "Google search": "https://www.google.com/search?q=" + quote_plus(query),
        "Google Maps: rental desks at the airport": "https://www.google.com/maps/search/?api=1&query="
        + quote_plus(f"car rental near {airport_code} airport"),
        "Google Maps: rental desks in town": "https://www.google.com/maps/search/?api=1&query="
        + quote_plus(f"car rental in {city}"),
    }


@dataclass
class DrivingCost:
    distance_km: float
    fuel_litres: float
    fuel_cost: float | None
    currency: str

    def to_dict(self) -> dict:
        return {"distance_km": round(self.distance_km, 1), "fuel_litres": round(self.fuel_litres, 1),
                "fuel_cost": None if self.fuel_cost is None else round(self.fuel_cost, 2), "currency": self.currency}


def driving_cost(distance_km: float, litres_per_100km: float = 7.0, price_per_litre: float | None = None,
                 currency: str = "") -> DrivingCost:
    """Fuel needed for a distance; the cost only if the traveller gives a local fuel price.

    7 L/100 km is a typical compact rental car; change it for the car you book (for an
    electric car, enter kWh/100 km and the price per kWh instead).
    """
    if distance_km < 0 or litres_per_100km <= 0:
        raise ValueError("distance must be >= 0 and consumption > 0")
    litres = distance_km * litres_per_100km / 100
    cost = litres * price_per_litre if price_per_litre is not None else None
    return DrivingCost(distance_km, litres, cost, currency)
