"""Turn a total budget into a plan: what the flights, hotel and daily spending will cost.

Flights and hotels come from live searches. Daily spending (food, local transport,
admissions) has no free worldwide price source, so it uses per-person-per-day
allowances that depend on the travel style. They are planning assumptions, shown
next to the numbers and editable everywhere (CLI flags, the app, the agent).

The flight and hotel are chosen together: every pair that fits the money left
after daily costs is scored on comfort minus a price penalty whose weight depends
on the travel style, and the best pair wins. If nothing fits, the cheapest pair is
returned with the shortfall so the traveller can see what would have to change.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .geo import haversine_km
from .providers.serpapi import FlightOption, Hotel

STYLES = ("budget", "moderate", "luxury")

# Per person per day, in USD. Converted to the traveller's currency at today's rate.
DAILY_ALLOWANCE_USD = {
    "budget": {"food": 35.0, "local_transport": 8.0, "activities": 15.0},
    "moderate": {"food": 70.0, "local_transport": 15.0, "activities": 30.0},
    "luxury": {"food": 150.0, "local_transport": 40.0, "activities": 60.0},
}
# How strongly price counts against comfort when choosing the flight and hotel.
PRICE_WEIGHT = {"budget": 3.0, "moderate": 1.5, "luxury": 0.5}
CONTINGENCY = 0.08  # share of the daily costs kept aside for the unexpected


@dataclass
class BudgetLine:
    category: str
    amount: float
    note: str = ""
    kind: str = "daily"  # "travel" (flights, hotel), "daily" or "contingency"


@dataclass
class Choice:
    flight: FlightOption | None
    hotel: Hotel | None
    cost: float
    score: float
    reason: str


@dataclass
class BudgetPlan:
    currency: str
    budget: float | None
    lines: list[BudgetLine] = field(default_factory=list)
    choice: Choice | None = None
    cheapest: Choice | None = None
    info: list[str] = field(default_factory=list)
    nothing_fits: bool = False

    @property
    def total(self) -> float:
        return sum(line.amount for line in self.lines)

    @property
    def remaining(self) -> float | None:
        return None if self.budget is None else self.budget - self.total

    @property
    def fits(self) -> bool | None:
        return None if self.budget is None else self.total <= self.budget + 0.005

    @property
    def notes(self) -> list[str]:
        out = list(self.info)
        if self.budget is None:
            return out
        if self.fits:
            out.append(f"{self.remaining:,.0f} {self.currency} left after everything, including contingency.")
        else:
            what = "Even the cheapest flight and hotel" if self.nothing_fits else "This plan"
            out.append(f"{what} go{'es' if what == 'This plan' else ''} over budget by {-self.remaining:,.0f} {self.currency}. "
                       "Options: fewer nights, the budget travel style, other airports or dates.")
        return out

    def add_daily(self, line: BudgetLine) -> None:
        """Add a daily-cost line (e.g. fuel once the driving distance is known) and resize the contingency."""
        line.kind = "daily"
        idx = next((i for i, l in enumerate(self.lines) if l.kind == "contingency"), len(self.lines))
        self.lines.insert(idx, line)
        for l in self.lines:
            if l.kind == "contingency":
                l.amount = CONTINGENCY * sum(x.amount for x in self.lines if x.kind == "daily")

    def to_dict(self) -> dict:
        return {"currency": self.currency, "budget": self.budget, "total": round(self.total, 2),
                "remaining": None if self.remaining is None else round(self.remaining, 2), "fits": self.fits,
                "lines": [line.__dict__ for line in self.lines], "notes": self.notes,
                "reason": self.choice.reason if self.choice else ""}


def daily_allowances(style: str, usd_to_currency: float, overrides: dict[str, float | None] | None = None) -> dict[str, float]:
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    out = {k: v * usd_to_currency for k, v in DAILY_ALLOWANCE_USD[style].items()}
    for k, v in (overrides or {}).items():
        if v is not None:
            if v < 0:
                raise ValueError(f"{k} cannot be negative")
            out[k] = float(v)
    return out


def hotel_cost(hotel: Hotel, nights: int) -> float:
    if hotel.total is not None:
        return hotel.total
    return (hotel.nightly or 0.0) * nights


def _hotel_quality(h: Hotel, center: tuple[float, float] | None) -> float:
    q = 2.0 * ((h.rating or 3.5) / 5) + 0.6 * ((h.stars or 2) / 5)
    if center and h.point:
        q -= 0.08 * haversine_km(center, h.point)  # every km from the sights costs time each day
    if h.free_cancellation:
        q += 0.1
    return q


def _flight_quality(f: FlightOption) -> float:
    q = -0.35 * f.stops - 0.03 * (f.total_minutes / 60)
    if any(l.get("overnight") for l in f.layovers):
        q -= 0.5
    return q


def choose(flights: list[FlightOption], hotels: list[Hotel], money: float | None, nights: int, style: str,
           center: tuple[float, float] | None = None) -> tuple[Choice | None, Choice | None]:
    """Best (flight, hotel) pair within ``money``, and the cheapest pair overall.

    Either list may be empty (no live search); the other is then chosen on its own.
    """
    fl: list[FlightOption | None] = list(flights) or [None]
    ho: list[Hotel | None] = list(hotels) or [None]
    if fl == [None] and ho == [None]:
        return None, None
    weight = PRICE_WEIGHT.get(style, 1.5)
    pairs = []
    for f in fl:
        for h in ho:
            cost = (f.price if f else 0.0) + (hotel_cost(h, nights) if h else 0.0)
            quality = (_flight_quality(f) if f else 0.0) + (_hotel_quality(h, center) if h else 0.0)
            pairs.append((f, h, cost, quality))
    cheapest_f, cheapest_h, cheapest_cost, cheapest_q = min(pairs, key=lambda p: (p[2], -p[3]))
    cheapest = Choice(cheapest_f, cheapest_h, cheapest_cost, cheapest_q, "Lowest total price")
    affordable = [p for p in pairs if money is None or p[2] <= money]
    if not affordable:
        return None, cheapest
    scale = money if money else max(p[2] for p in pairs) or 1.0
    best = max(affordable, key=lambda p: (p[3] - weight * p[2] / scale, -p[2]))
    f, h, cost, quality = best
    bits = []
    if h:
        bits.append(f"{h.name} ({h.rating or 'unrated'}" + (f", {h.stars}-star" if h.stars else "") + ")")
    if f:
        bits.append(f"{f.airlines}, {'nonstop' if f.stops == 0 else str(f.stops) + ' stop' + ('s' if f.stops > 1 else '')}, {f.duration}")
    reason = "Best balance of comfort and price for a " + style + " trip: " + "; ".join(bits)
    return Choice(f, h, cost, quality - weight * cost / scale, reason), cheapest


def build(budget: float | None, currency: str, travelers: int, days: int, nights: int, style: str,
          allowances: dict[str, float], flights: list[FlightOption], hotels: list[Hotel],
          center: tuple[float, float] | None = None, car_per_day: float | None = None,
          round_trip: bool = True) -> BudgetPlan:
    """``days`` counts days at the destination (daily costs); ``nights`` the hotel nights."""
    plan = BudgetPlan(currency.upper(), budget)
    daily = [
        BudgetLine("Food", allowances["food"] * travelers * days,
                   f"{allowances['food']:,.0f} per person per day ({style} allowance)"),
        BudgetLine("Local transport", allowances["local_transport"] * travelers * days,
                   f"{allowances['local_transport']:,.0f} per person per day"),
        BudgetLine("Sights and activities", allowances["activities"] * travelers * days,
                   f"{allowances['activities']:,.0f} per person per day"),
    ]
    if car_per_day:
        daily.append(BudgetLine("Car rental", car_per_day * days, f"{car_per_day:,.0f} per day (your quote)"))
    fixed = sum(line.amount for line in daily)
    contingency = BudgetLine("Contingency", fixed * CONTINGENCY, f"{CONTINGENCY:.0%} of daily costs", "contingency")
    money_for_travel = None if budget is None else budget - fixed - contingency.amount

    choice, cheapest = choose(flights, hotels, money_for_travel, nights, style, center)
    plan.cheapest = cheapest
    plan.choice = choice or cheapest
    plan.nothing_fits = budget is not None and choice is None and cheapest is not None
    picked = plan.choice
    if picked and picked.flight:
        kind = "round trip" if round_trip else "one way"
        plan.lines.append(BudgetLine("Flights", picked.flight.price, f"{picked.flight.airlines}, whole party, {kind}", "travel"))
    elif not flights:
        plan.info.append("Flights are not priced (no live flight search). Add a SerpApi key for real fares.")
    if picked and picked.hotel:
        plan.lines.append(BudgetLine("Hotel", hotel_cost(picked.hotel, nights), f"{picked.hotel.name}, {nights} nights", "travel"))
    elif not hotels and nights:
        plan.info.append("The hotel is not priced (no live hotel search). Add a SerpApi key for real rates.")
    plan.lines.extend(daily)
    plan.lines.append(contingency)
    if money_for_travel is not None and money_for_travel <= 0:
        plan.info.append("Daily costs alone use the whole budget. Lower the daily allowances or raise the budget.")
    return plan
