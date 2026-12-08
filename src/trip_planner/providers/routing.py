"""Real road and footpath routes from OpenStreetMap (FOSSGIS OSRM servers, no key).

routing.openstreetmap.de runs separate OSRM instances for cars, bikes and walking.
It is a free community service with a fair-use policy, so the planner asks for one
route per trip day and caches the answers. When the service cannot be reached the
planner falls back to a clearly labelled straight-line estimate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..geo import haversine_km
from ..http import Http, ProviderError

BASE = "https://routing.openstreetmap.de"
PROFILES = {"car": "routed-car", "foot": "routed-foot", "bike": "routed-bike"}

# Used only for estimates: straight-line distance x detour factor at an average speed.
DETOUR = {"car": 1.35, "foot": 1.25, "bike": 1.3}
SPEED_KMH = {"car": 35.0, "foot": 4.5, "bike": 14.0}


@dataclass
class Route:
    profile: str
    distance_km: float
    duration_min: float
    legs: list[tuple[float, float]] = field(default_factory=list)  # (km, minutes) per leg
    geometry: list[tuple[float, float]] = field(default_factory=list)  # (lon, lat) pairs, GeoJSON order
    estimated: bool = False

    def to_dict(self) -> dict:
        return {"profile": self.profile, "distance_km": round(self.distance_km, 2),
                "duration_min": round(self.duration_min, 1), "estimated": self.estimated,
                "legs": [(round(k, 2), round(m, 1)) for k, m in self.legs]}


def route(http: Http, points: list[tuple[float, float]], profile: str = "foot") -> Route:
    """Route through ``points`` (lat, lon) in order. Falls back to an estimate if offline."""
    if len(points) < 2:
        return Route(profile, 0.0, 0.0)
    coords = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in points)
    url = f"{BASE}/{PROFILES[profile]}/route/v1/driving/{coords}"
    try:
        data = http.get_json(url, {"overview": "simplified", "geometries": "geojson"}, ttl=30 * 86400)
        if data.get("code") != "Ok" or not data.get("routes"):
            raise ProviderError(data.get("message") or "no route found")
        r = data["routes"][0]
        return Route(profile, r["distance"] / 1000, r["duration"] / 60,
                     [(leg["distance"] / 1000, leg["duration"] / 60) for leg in r.get("legs", [])],
                     [tuple(c) for c in r.get("geometry", {}).get("coordinates", [])])
    except ProviderError:
        return estimate(points, profile)


def estimate(points: list[tuple[float, float]], profile: str = "foot") -> Route:
    legs = []
    for a, b in zip(points, points[1:]):
        km = haversine_km(a, b) * DETOUR[profile]
        legs.append((km, km / SPEED_KMH[profile] * 60))
    return Route(profile, sum(k for k, _ in legs), sum(m for _, m in legs), legs,
                 [(lon, lat) for lat, lon in points], estimated=True)
