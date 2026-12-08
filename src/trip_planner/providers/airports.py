"""Airports with scheduled passenger service, from OurAirports (public domain).

The package ships a 3,245-row extract (large and medium airports that have
scheduled service and an IATA code), so finding the airports near any city
needs no network call. ``trip-planner update-airports`` refreshes it.
"""

from __future__ import annotations

import csv
import io
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path

from ..geo import haversine_km
from ..http import USER_AGENT

SOURCE_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"


@dataclass(frozen=True)
class Airport:
    iata: str
    name: str
    kind: str  # "large" or "medium"
    lat: float
    lon: float
    city: str
    country: str
    distance_km: float = 0.0

    @property
    def point(self) -> tuple[float, float]:
        return (self.lat, self.lon)


@lru_cache(maxsize=1)
def all_airports() -> tuple[Airport, ...]:
    text = resources.files("trip_planner").joinpath("data/airports.csv").read_text(encoding="utf-8")
    return tuple(
        Airport(r["iata"], r["name"], r["type"], float(r["lat"]), float(r["lon"]), r["municipality"], r["country"])
        for r in csv.DictReader(io.StringIO(text))
    )


def by_code(code: str) -> Airport | None:
    code = code.strip().upper()
    for a in all_airports():
        if a.iata == code:
            return a
    return None


def nearest(lat: float, lon: float, limit: int = 3, max_km: float = 250.0) -> list[Airport]:
    """Airports a traveller would realistically fly into for a place.

    Large airports are preferred: a medium airport counts as if it were 60% farther
    away, so a hub 90 km out can beat a regional field 60 km out. Results within
    ``max_km`` are returned; if none are that close, the closest few anyway
    (remote destinations still need a way in).
    """
    scored = []
    for a in all_airports():
        d = haversine_km((lat, lon), a.point)
        penalty = 1.0 if a.kind == "large" else 1.6
        scored.append((d * penalty, d, a))
    scored.sort(key=lambda t: (t[0], t[2].iata))
    within = [t for t in scored if t[1] <= max_km] or scored[:limit]
    return [Airport(**{**a.__dict__, "distance_km": round(d, 1)}) for _, d, a in within[:limit]]


def refresh(target: Path) -> int:
    """Download the full OurAirports file and rewrite the slim extract. Returns the row count."""
    req = urllib.request.Request(SOURCE_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        rows = list(csv.DictReader(io.StringIO(resp.read().decode("utf-8"))))
    keep = [r for r in rows if r["scheduled_service"] == "yes" and len(r["iata_code"]) == 3
            and r["type"] in ("large_airport", "medium_airport")]
    keep.sort(key=lambda r: r["iata_code"])
    with open(target, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["iata", "name", "type", "lat", "lon", "municipality", "country"])
        for r in keep:
            w.writerow([r["iata_code"], r["name"], r["type"].replace("_airport", ""),
                        round(float(r["latitude_deg"]), 5), round(float(r["longitude_deg"]), 5),
                        r["municipality"], r["iso_country"]])
    all_airports.cache_clear()
    return len(keep)
