"""Find a city anywhere in the world (Open-Meteo geocoding, GeoNames data, no key)."""

from __future__ import annotations

from dataclasses import dataclass

from ..http import Http, ProviderError

URL = "https://geocoding-api.open-meteo.com/v1/search"


@dataclass(frozen=True)
class Location:
    name: str
    country: str
    country_code: str
    region: str
    lat: float
    lon: float
    timezone: str
    population: int = 0

    @property
    def label(self) -> str:
        parts = [self.name]
        if self.region and self.region != self.name:
            parts.append(self.region)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)

    @property
    def point(self) -> tuple[float, float]:
        return (self.lat, self.lon)


def search(http: Http, name: str, count: int = 5) -> list[Location]:
    """Candidate places for a name, most relevant first (GeoNames ranks big cities first)."""
    query, _, hint = name.partition(",")
    query = query.strip()
    if not query:
        raise ProviderError("Type a city or place name")
    data = http.get_json(URL, {"name": query, "count": count, "language": "en", "format": "json"}, ttl=30 * 86400)
    found = [
        Location(
            name=r["name"],
            country=r.get("country", ""),
            country_code=r.get("country_code", ""),
            region=r.get("admin1", ""),
            lat=float(r["latitude"]),
            lon=float(r["longitude"]),
            timezone=r.get("timezone", "UTC"),
            population=int(r.get("population") or 0),
        )
        for r in data.get("results", [])
    ]
    hint = hint.strip().lower()
    if hint:
        # "Paris, US" or "Paris, Texas": keep candidates whose country or region matches.
        narrowed = [loc for loc in found if hint in (loc.country.lower(), loc.country_code.lower(), loc.region.lower())]
        found = narrowed or found
    return found


def resolve(http: Http, name: str) -> Location:
    """The single best match for a place name, or a clear error."""
    found = search(http, name)
    if not found:
        raise ProviderError(f"Could not find a place called '{name}'. Try adding the country, e.g. 'Paris, France'.")
    return found[0]
