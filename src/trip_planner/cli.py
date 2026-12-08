"""Command line interface: ``trip-planner <command>``. Run ``trip-planner -h`` for the list."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import __version__, exports
from .expenses import CATEGORIES, Ledger, LedgerError, fmt, settle_up
from .http import ProviderError
from .planner import PACES, Services, TripRequest, build_plan, find_airports
from .providers import airports, cars, currency, geocode, places, routing, serpapi, weather


def _services(args) -> Services:
    return Services.demo() if args.demo else Services.live(use_cache=not args.no_cache)


def _interests(text: str | None) -> list[str]:
    return [x.strip().lower() for x in (text or "").split(",") if x.strip()]


def cmd_plan(args) -> int:
    req = TripRequest(
        origin=args.origin, destination=args.destination, start=args.depart, end=args.return_date,
        adults=args.adults, children=args.children, budget=args.budget, currency=args.currency,
        interests=_interests(args.interests) or ["landmarks", "museums", "history"], pace=args.pace,
        style=args.style, radius_km=args.radius, cabin=args.cabin, nonstop_only=args.nonstop,
        search_flights=not args.no_flights, search_hotels=not args.no_hotels, rent_car=args.car,
        car_per_day=args.car_per_day, litres_per_100km=args.l100, fuel_price=args.fuel_price,
        food_per_day=args.food, transport_per_day=args.transport, activities_per_day=args.activities,
        restaurants=not args.no_restaurants)
    plan = build_plan(req, _services(args))
    md = exports.markdown(plan)
    wrote = []
    for target, text in ((args.md, md), (args.json, exports.to_json(plan)), (args.ics, exports.ics(plan))):
        if target:
            Path(target).write_text(text, encoding="utf-8", newline="" if target == args.ics else None)
            wrote.append(target)
    if wrote:
        print("Wrote " + ", ".join(wrote))
        if plan.budget and plan.budget.budget is not None:
            print(plan.budget.notes[-1])
    else:
        sys.stdout.write(md)
    return 0


def cmd_places(args) -> int:
    s = _services(args)
    loc = geocode.resolve(s.http, args.destination)
    ranked = places.rank(places.famous_places(s.http, loc.lat, loc.lon, args.radius), _interests(args.interests))
    picks = places.select(ranked, args.limit, _interests(args.interests) or None)
    print(f"Famous places near {loc.label}:")
    for i, p in enumerate(picks, 1):
        print(f"{i:2d}. {p.name} [{p.category}] {p.distance_km:.1f} km - {exports.clean(p.description)}")
    return 0


def cmd_flights(args) -> int:
    s = _services(args)
    _, a = find_airports(s.http, args.origin)
    _, b = find_airports(s.http, args.destination)
    res = serpapi.search_flights(s.http, [x.iata for x in a], [x.iata for x in b], args.depart, args.return_date,
                                 args.adults, 0, args.cabin, args.currency, args.nonstop, key=s.serpapi_key)
    print(f"{' / '.join(x.iata for x in a)} to {' / '.join(x.iata for x in b)}, {args.depart}"
          + (f" to {args.return_date}" if args.return_date else " one way") + (" (sample data)" if s.sample_data else ""))
    for o in sorted(res.options, key=lambda o: o.price):
        print(f"  {o.price:>8,.0f} {args.currency}  {o.route:<16} {o.depart} to {o.arrive}  {o.duration}  "
              f"{'nonstop' if o.stops == 0 else str(o.stops) + ' stop(s)'}  {o.airlines}")
    if res.price_level:
        print(f"Google rates these prices as {res.price_level}.")
    return 0


def cmd_hotels(args) -> int:
    s = _services(args)
    loc = geocode.resolve(s.http, args.destination)
    hotels = serpapi.search_hotels(s.http, f"{loc.name}, {loc.country}", args.check_in, args.check_out, args.adults,
                                   0, args.currency, max_price=args.max_price, sort=args.sort, key=s.serpapi_key)
    print(f"Hotels in {loc.label}, {args.check_in} to {args.check_out}" + (" (sample data)" if s.sample_data else ""))
    for h in hotels:
        print(f"  {h.nightly:>7,.0f} {args.currency}/night  {h.rating or '-':>4}  {h.name}"
              + (f" ({h.stars}-star)" if h.stars else ""))
    return 0


def cmd_weather(args) -> int:
    s = _services(args)
    loc = geocode.resolve(s.http, args.destination)
    w = weather.trip_weather(s.http, loc.lat, loc.lon, date.fromisoformat(args.start), date.fromisoformat(args.end), s.today)
    print(f"{loc.label}: {w.note}")
    for d in w.days:
        rain = f"{d.rain_chance}% rain" if d.rain_chance is not None else f"{d.precip_mm} mm"
        print(f"  {d.day}  {d.summary:<14} {d.t_min} to {d.t_max} °C  {rain}")
    return 0


def cmd_convert(args) -> int:
    s = _services(args)
    rates = currency.latest(s.http, args.src)
    print(f"{args.amount:,.2f} {args.src.upper()} = {rates.convert(args.amount, args.src, args.dst):,.2f} {args.dst.upper()} "
          f"(ECB rate of {rates.date})")
    return 0


def cmd_drive(args) -> int:
    s = _services(args)
    a, b = geocode.resolve(s.http, args.origin), geocode.resolve(s.http, args.destination)
    r = routing.route(s.http, [a.point, b.point], "car")
    cost = cars.driving_cost(r.distance_km, args.l100, args.fuel_price, currency.currency_for(b.country_code) or "")
    print(f"{a.label} to {b.label}: {r.distance_km:,.0f} km, {r.duration_min // 60:.0f} h {r.duration_min % 60:.0f} min"
          + (" (estimate)" if r.estimated else ""))
    line = f"Fuel: {cost.fuel_litres:,.1f} litres at {args.l100} L/100 km"
    if cost.fuel_cost is not None:
        line += f", about {cost.fuel_cost:,.2f} {cost.currency}"
    print(line)
    return 0


def cmd_ask(args) -> int:
    from .agent import TripAgent

    agent = TripAgent(_services(args))
    print(agent.ask(" ".join(args.question)))
    if agent.plan and args.md:
        Path(args.md).write_text(exports.markdown(agent.plan), encoding="utf-8")
        print(f"Wrote {args.md}")
    return 0


def cmd_split(args) -> int:
    path = Path(args.file)
    if args.action == "new":
        Ledger(args.members.split(","), args.currency).save(path)
        print(f"Created {path}")
        return 0
    ledger = Ledger.load(path)
    if args.action == "add":
        ledger.add(args.payer, args.amount, args.description, args.category,
                   args.among.split(",") if args.among else None)
        ledger.save(path)
    cur = ledger.currency
    print(f"Total spent: {fmt(ledger.total(), cur)}")
    for m, b in ledger.balances().items():
        print(f"  {m:<12} paid {fmt(ledger.paid()[m], cur):>14}   balance {fmt(b, cur):>14}")
    transfers = settle_up(ledger.balances())
    print("Settle up:" if transfers else "Everyone is even.")
    for d, c, cents in transfers:
        print(f"  {d} pays {c} {fmt(cents, cur)}")
    return 0


def cmd_update_airports(args) -> int:
    target = Path(__file__).parent / "data" / "airports.csv"
    print(f"Saved {airports.refresh(target)} airports to {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trip-planner", description="Plan a trip to anywhere in the world.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--demo", action="store_true", help="use recorded data (offline, no keys needed)")
    common.add_argument("--no-cache", action="store_true", help="ignore the local response cache")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("plan", parents=[common], help="build a full trip plan")
    sp.add_argument("--from", dest="origin", required=True, help="city or IATA code you leave from")
    sp.add_argument("--to", dest="destination", required=True, help="destination city")
    sp.add_argument("--depart", required=True, help="YYYY-MM-DD")
    sp.add_argument("--return", dest="return_date", required=True, help="YYYY-MM-DD")
    sp.add_argument("--adults", type=int, default=2)
    sp.add_argument("--children", type=int, default=0)
    sp.add_argument("--budget", type=float, help="total for the whole party")
    sp.add_argument("--currency", default="USD")
    sp.add_argument("--interests", help=f"comma separated: {', '.join(places.INTERESTS)}")
    sp.add_argument("--pace", choices=list(PACES), default="balanced")
    sp.add_argument("--style", choices=["budget", "moderate", "luxury"], default="moderate")
    sp.add_argument("--radius", type=float, default=8.0, help="km around the destination to look for sights")
    sp.add_argument("--cabin", choices=list(serpapi.CLASSES), default="economy")
    sp.add_argument("--nonstop", action="store_true")
    sp.add_argument("--car", action="store_true", help="plan with a rental car")
    sp.add_argument("--car-per-day", type=float, help="rental quote per day, in your currency")
    sp.add_argument("--l100", type=float, default=7.0, help="car fuel use, litres per 100 km")
    sp.add_argument("--fuel-price", type=float, help="local fuel price per litre")
    sp.add_argument("--food", type=float, help="food per person per day (overrides the style allowance)")
    sp.add_argument("--transport", type=float, help="local transport per person per day")
    sp.add_argument("--activities", type=float, help="admissions and activities per person per day")
    sp.add_argument("--no-flights", action="store_true")
    sp.add_argument("--no-hotels", action="store_true")
    sp.add_argument("--no-restaurants", action="store_true")
    sp.add_argument("--md", help="write the plan as Markdown")
    sp.add_argument("--json", help="write the plan as JSON")
    sp.add_argument("--ics", help="write flights and stops as a calendar file")
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("places", parents=[common], help="famous places near a destination")
    sp.add_argument("destination")
    sp.add_argument("--interests")
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--radius", type=float, default=8.0)
    sp.set_defaults(func=cmd_places)

    sp = sub.add_parser("flights", parents=[common], help="live flight search")
    sp.add_argument("origin")
    sp.add_argument("destination")
    sp.add_argument("depart")
    sp.add_argument("--return", dest="return_date")
    sp.add_argument("--adults", type=int, default=1)
    sp.add_argument("--cabin", choices=list(serpapi.CLASSES), default="economy")
    sp.add_argument("--nonstop", action="store_true")
    sp.add_argument("--currency", default="USD")
    sp.set_defaults(func=cmd_flights)

    sp = sub.add_parser("hotels", parents=[common], help="live hotel search")
    sp.add_argument("destination")
    sp.add_argument("check_in")
    sp.add_argument("check_out")
    sp.add_argument("--adults", type=int, default=2)
    sp.add_argument("--currency", default="USD")
    sp.add_argument("--max-price", type=int)
    sp.add_argument("--sort", choices=["relevance", "price", "rating", "reviews"], default="relevance")
    sp.set_defaults(func=cmd_hotels)

    sp = sub.add_parser("weather", parents=[common], help="forecast or typical weather for dates")
    sp.add_argument("destination")
    sp.add_argument("start")
    sp.add_argument("end")
    sp.set_defaults(func=cmd_weather)

    sp = sub.add_parser("convert", parents=[common], help="convert money at today's ECB rate")
    sp.add_argument("amount", type=float)
    sp.add_argument("src")
    sp.add_argument("dst")
    sp.set_defaults(func=cmd_convert)

    sp = sub.add_parser("drive", parents=[common], help="road distance, time and fuel between two places")
    sp.add_argument("origin")
    sp.add_argument("destination")
    sp.add_argument("--l100", type=float, default=7.0)
    sp.add_argument("--fuel-price", type=float)
    sp.set_defaults(func=cmd_drive)

    sp = sub.add_parser("ask", parents=[common], help="describe a trip in plain words; Claude plans it")
    sp.add_argument("question", nargs="+")
    sp.add_argument("--md", help="write the resulting plan as Markdown")
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("split", help="split shared expenses and settle up")
    sp.add_argument("action", choices=["new", "add", "show"])
    sp.add_argument("file", help="ledger JSON file")
    sp.add_argument("payer", nargs="?")
    sp.add_argument("amount", nargs="?")
    sp.add_argument("description", nargs="?")
    sp.add_argument("--members", help="for new: comma separated names")
    sp.add_argument("--currency", default="USD")
    sp.add_argument("--category", choices=CATEGORIES, default="other")
    sp.add_argument("--among", help="comma separated names sharing this expense (default everyone)")
    sp.set_defaults(func=cmd_split)

    sp = sub.add_parser("update-airports", help="refresh the bundled airport list from OurAirports")
    sp.set_defaults(func=cmd_update_airports)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "split":
        if args.action == "new" and not args.members:
            parser.error("split new needs --members")
        if args.action == "add" and not (args.payer and args.amount and args.description):
            parser.error("split add needs PAYER AMOUNT DESCRIPTION")
    try:
        return args.func(args)
    except (ProviderError, LedgerError, ValueError, RuntimeError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
