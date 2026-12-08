"""Weather for the trip dates (Open-Meteo, no key).

* Trips starting within the 16-day forecast window get the real daily forecast.
* Later trips get "typical weather": the same calendar dates averaged over the
  previous three years from Open-Meteo's historical archive. The result says
  which one it is, so the UI never passes history off as a forecast.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ..http import Http, ProviderError

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_DAYS = 16

# WMO weather interpretation codes used by Open-Meteo.
WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Freezing fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Rain showers",
       81: "Rain showers", 82: "Violent rain showers", 85: "Snow showers", 86: "Heavy snow showers",
       95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}


@dataclass
class DayWeather:
    day: str
    t_max: float | None
    t_min: float | None
    precip_mm: float | None
    rain_chance: int | None = None  # forecast only
    summary: str = ""
    sunrise: str = ""
    sunset: str = ""

    @property
    def wet(self) -> bool:
        """True when rain is likely enough to favour indoor sights that day."""
        if self.rain_chance is not None and self.rain_chance >= 50:
            return True
        return (self.precip_mm or 0) >= 2.0


@dataclass
class TripWeather:
    kind: str  # "forecast" or "typical"
    days: list[DayWeather]
    note: str

    def for_day(self, day: str) -> DayWeather | None:
        return next((d for d in self.days if d.day == day), None)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "note": self.note, "days": [d.__dict__ for d in self.days]}


def trip_weather(http: Http, lat: float, lon: float, start: date, end: date, today: date | None = None) -> TripWeather:
    today = today or date.today()
    if start <= today + timedelta(days=FORECAST_DAYS - 1) and end >= today:
        return _forecast(http, lat, lon, max(start, today), min(end, today + timedelta(days=FORECAST_DAYS - 1)))
    return _typical(http, lat, lon, start, end, today)


def _forecast(http: Http, lat: float, lon: float, start: date, end: date) -> TripWeather:
    data = http.get_json(FORECAST_URL, {
        "latitude": round(lat, 4), "longitude": round(lon, 4),
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "precipitation_probability_max,sunrise,sunset",
        "timezone": "auto", "start_date": start.isoformat(), "end_date": end.isoformat(),
    }, ttl=3 * 3600)
    d = data.get("daily") or {}
    days = []
    for i, day in enumerate(d.get("time", [])):
        code = _at(d, "weather_code", i)
        days.append(DayWeather(day, _at(d, "temperature_2m_max", i), _at(d, "temperature_2m_min", i),
                               _at(d, "precipitation_sum", i), _at(d, "precipitation_probability_max", i),
                               WMO.get(code, "") if code is not None else "",
                               (_at(d, "sunrise", i) or "")[-5:], (_at(d, "sunset", i) or "")[-5:]))
    return TripWeather("forecast", days, "Open-Meteo daily forecast")


def _typical(http: Http, lat: float, lon: float, start: date, end: date, today: date) -> TripWeather:
    """Average of the same dates over the last three complete years."""
    n = (end - start).days + 1
    sums: list[dict[str, list[float]]] = [{"tmax": [], "tmin": [], "p": []} for _ in range(n)]
    years = []
    last = today.year
    while _same_day(start, last) + timedelta(days=n - 1) >= today:
        last -= 1  # most recent year whose same dates are fully in the past
    for year in (last - 2, last - 1, last):
        s = _same_day(start, year)
        e = s + timedelta(days=n - 1)
        try:
            data = http.get_json(ARCHIVE_URL, {
                "latitude": round(lat, 4), "longitude": round(lon, 4), "start_date": s.isoformat(),
                "end_date": e.isoformat(), "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "auto"}, ttl=180 * 86400)
        except ProviderError:
            continue
        d = data.get("daily") or {}
        for i in range(min(n, len(d.get("time", [])))):
            for key, field in (("tmax", "temperature_2m_max"), ("tmin", "temperature_2m_min"), ("p", "precipitation_sum")):
                v = _at(d, field, i)
                if v is not None:
                    sums[i][key].append(v)
        years.append(year)
    if not years:
        raise ProviderError("No weather history is available for this place")
    days = []
    for i in range(n):
        avg = {k: (round(sum(v) / len(v), 1) if v else None) for k, v in sums[i].items()}
        days.append(DayWeather((start + timedelta(days=i)).isoformat(), avg["tmax"], avg["tmin"], avg["p"],
                               summary="Typical"))
    return TripWeather("typical", days, f"Too far ahead for a forecast: averages of the same dates in {years[0]} to {years[-1]}")


def _same_day(d: date, year: int) -> date:
    if d.month == 2 and d.day == 29:
        return date(year, 2, 28)
    return d.replace(year=year)


def _at(daily: dict, key: str, i: int):
    values = daily.get(key) or []
    return values[i] if i < len(values) else None
