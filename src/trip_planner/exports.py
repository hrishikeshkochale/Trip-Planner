"""Export a plan as Markdown (to read or print), JSON (to reuse) or iCalendar (to import)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .planner import TripPlan


def clean(text: str) -> str:
    """Plain hyphens instead of en and em dashes (source data often contains them)."""
    return str(text).replace("\u2013", "-").replace("\u2014", "-")


def money(amount: float | None, currency: str) -> str:
    if amount is None:
        return "not priced"
    return f"{amount:,.0f} {currency}"


def markdown(plan: TripPlan) -> str:
    r = plan.request
    cur = r.currency
    out: list[str] = []
    add = out.append
    add(f"# Trip to {plan.destination.label}")
    add("")
    party = f"{r.adults} adult{'s' if r.adults > 1 else ''}" + (f", {r.children} children" if r.children else "")
    add(f"{r.start:%a %d %b %Y} to {r.end:%a %d %b %Y} | {party} | from {plan.origin.label} | "
        f"{r.style} style, {r.pace} pace")
    if plan.sample_data:
        add("")
        add("> Demo mode: flights, hotels, restaurants and rental desks are illustrative samples with "
            "fictional names. Places, weather, routes and exchange rates are real recorded data.")
    for w in plan.warnings:
        add("")
        add(f"> Note: {clean(w)}")

    b = plan.budget
    if b:
        add("")
        add("## Budget")
        add("")
        add("| Item | Amount | Detail |")
        add("|---|---:|---|")
        for line in b.lines:
            add(f"| {line.category} | {money(line.amount, cur)} | {clean(line.note)} |")
        add(f"| **Total** | **{money(b.total, cur)}** | |")
        if b.budget is not None:
            add(f"| Budget | {money(b.budget, cur)} | {'fits' if b.fits else 'over budget'} |")
        for n in b.notes:
            add("")
            add(clean(n))
        if b.choice and b.choice.reason:
            add("")
            add(clean(b.choice.reason) + ".")

    add("")
    add("## Flights")
    add("")
    if plan.flight:
        add(f"**Outbound:** {_flight_line(plan.flight, cur)}")
        if plan.return_flight:
            add("")
            add(f"**Return:** {_flight_line(plan.return_flight, cur, price=False)}")
        others = [o for o in (plan.flights.options if plan.flights else []) if o is not plan.flight][:3]
        if others:
            add("")
            add("Other options:")
            add("")
            for o in others:
                add(f"- {_flight_line(o, cur)}")
    else:
        add("No flight chosen. " + ("Airports near you: " + ", ".join(a.iata for a in plan.origin_airports)
                                    + "; near the destination: " + ", ".join(a.iata for a in plan.destination_airports) + "."))

    add("")
    add("## Hotel")
    add("")
    if plan.hotel:
        h = plan.hotel
        add(f"**{h.name}**: {money(h.nightly, cur)} a night, {money(h.total, cur)} in total. "
            f"Rating {h.rating or 'n/a'} ({h.reviews:,} reviews)" + (f", {h.stars}-star" if h.stars else "")
            + (", free cancellation" if h.free_cancellation else "") + ".")
        if h.nearby:
            add("")
            add("Nearby: " + clean("; ".join(h.nearby)))
        others = [x for x in plan.hotels if x is not h][:4]
        if others:
            add("")
            add("Other options: " + "; ".join(f"{x.name} ({money(x.nightly, cur)}/night, {x.rating or 'n/a'})" for x in others))
    else:
        add("No hotel chosen.")

    add("")
    add("## Day by day")
    for d in plan.days:
        add("")
        head = f"### {d.title}"
        if d.weather and d.stops:
            w = d.weather
            temp = f"{w.t_min:.0f} to {w.t_max:.0f} °C" if w.t_min is not None and w.t_max is not None else ""
            rain = f", {w.rain_chance}% rain" if w.rain_chance is not None else (f", {w.precip_mm} mm" if w.precip_mm else "")
            head += f" ({', '.join(x for x in [w.summary, temp] if x)}{rain})"
        add(head)
        for n in d.notes:
            add(f"- {clean(n)}")
        if d.stops:
            add("")
            add("| Time | Place | Getting there |")
            add("|---|---|---|")
            for st in d.stops:
                name = f"[{clean(st.place.name)}]({st.place.wikipedia})" if st.place.wikipedia else clean(st.place.name)
                add(f"| {st.arrive} to {st.leave} | {name} ({st.place.category}) | {st.mode}, {st.travel_min:.0f} min |")
            if d.lunch:
                add("")
                add(f"Lunch: {d.lunch}")
            if d.route:
                add("")
                add(f"Route length {d.route.distance_km:.1f} km along footpaths (longer hops by transit or car)"
                    + (", estimated" if d.route.estimated else ""))
        elif not d.notes:
            add("- Free day")

    if plan.extras:
        add("")
        add("## More to see if you have time")
        add("")
        for p in plan.extras:
            add(f"- {clean(p.name)}: {clean(p.description)}")

    add("")
    add("## Getting around")
    add("")
    if plan.transfer:
        add(f"Airport to {'hotel' if plan.hotel else 'city centre'}: {plan.transfer.distance_km:.0f} km, about "
            f"{plan.transfer.duration_min:.0f} min by car" + (" (estimate)" if plan.transfer.estimated else "") + ".")
    if plan.rental_links:
        add("")
        add("Car rental search: " + " | ".join(f"[{k}]({v})" for k, v in plan.rental_links.items()))
    for desk in plan.rental_desks[:5]:
        add(f"- {desk.name}, {desk.rating or 'n/a'} ({desk.reviews:,} reviews), {desk.address}")
    if plan.driving:
        dc = plan.driving
        cost = f", fuel about {dc.fuel_cost:,.0f} {dc.currency}" if dc.fuel_cost is not None else ""
        add("")
        add(f"Driving: {dc.distance_km:,.0f} km, {dc.fuel_litres:,.0f} litres{cost}.")

    if plan.restaurants:
        add("")
        add("## Restaurants near the hotel")
        add("")
        for x in plan.restaurants[:8]:
            add(f"- {x.name} ({clean(x.kind)}), {x.rating or 'n/a'} ({x.reviews:,} reviews)" + (f", {clean(x.price)}" if x.price else ""))

    add("")
    add("## Sources")
    add("")
    add("Places: Wikidata (CC0). Weather: Open-Meteo. Routes: OpenStreetMap via routing.openstreetmap.de. "
        "Exchange rates: Frankfurter (ECB). Airports: OurAirports. Flights, hotels and local businesses: "
        "Google via SerpApi" + (" (sample data in demo mode)." if plan.sample_data else "."))
    return "\n".join(out) + "\n"


def _flight_line(f, cur: str, price: bool = True) -> str:
    stops = "nonstop" if f.stops == 0 else f"{f.stops} stop" + ("s" if f.stops > 1 else "")
    legs = ", ".join(f"{leg.airline} {leg.number}" for leg in f.legs)
    text = f"{f.route}, {f.depart} to {f.arrive}, {f.duration}, {stops} ({legs})"
    if price:
        text += f", {money(f.price, cur)}"
    return text


def to_json(plan: TripPlan) -> str:
    return json.dumps(plan.to_dict(), indent=2, ensure_ascii=False, default=str)


# -- iCalendar -------------------------------------------------------------------------------
def _esc(text: str) -> str:
    return clean(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> list[str]:
    """RFC 5545 folding: lines of at most 75 octets, continuation lines start with a space."""
    out, current = [], ""
    for ch in line:
        limit = 75 if not out else 74
        if len((current + ch).encode("utf-8")) > limit:
            out.append(current)
            current = ch
        else:
            current += ch
    out.append(current)
    return [out[0]] + [" " + x for x in out[1:]]


def _stamp(local: str) -> str:
    """'2026-12-15 07:55' or ('2026-12-15', '07:55') to 20261215T075500."""
    return local.replace("-", "").replace(":", "").replace(" ", "T") + "00"


def ics(plan: TripPlan) -> str:
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tz_dest = plan.destination.timezone or "UTC"
    tz_origin = plan.origin.timezone or "UTC"
    events: list[list[str]] = []

    def event(uid: str, summary: str, start: str, end: str, tz_start: str, tz_end: str,
              location: str = "", description: str = "", geo: tuple[float, float] | None = None) -> None:
        ev = ["BEGIN:VEVENT", f"UID:{uid}@trip-planner", f"DTSTAMP:{now}",
              f"DTSTART;TZID={tz_start}:{_stamp(start)}", f"DTEND;TZID={tz_end}:{_stamp(end)}",
              f"SUMMARY:{_esc(summary)}"]
        if location:
            ev.append(f"LOCATION:{_esc(location)}")
        if description:
            ev.append(f"DESCRIPTION:{_esc(description)}")
        if geo:
            ev.append(f"GEO:{geo[0]:.5f};{geo[1]:.5f}")
        ev.append("END:VEVENT")
        events.append(ev)

    key = f"{plan.request.start:%Y%m%d}-{plan.destination.name}".replace(" ", "")
    for tag, f, tz_a, tz_b in (("out", plan.flight, tz_origin, tz_dest), ("back", plan.return_flight, tz_dest, tz_origin)):
        if f:
            event(f"{key}-{tag}", f"Flight {f.route} ({f.airlines})", f.depart, f.arrive, tz_a, tz_b,
                  f.legs[0].origin, ", ".join(f"{l.airline} {l.number} {l.origin}-{l.destination}" for l in f.legs))
    for d in plan.days:
        for i, st in enumerate(d.stops):
            event(f"{key}-{d.date}-{i}", st.place.name, f"{d.date} {st.arrive}", f"{d.date} {st.leave}", tz_dest, tz_dest,
                  st.place.name, f"{st.place.description}. {st.place.wikipedia}".strip(". "), st.place.point)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//trip-planner//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_esc('Trip to ' + plan.destination.name)}"]
    for ev in events:
        lines.extend(ev)
    lines.append("END:VCALENDAR")
    return "\r\n".join(part for line in lines for part in _fold(line)) + "\r\n"
