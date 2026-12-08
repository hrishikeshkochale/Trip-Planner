"""Streamlit app: ``streamlit run src/trip_planner/app.py`` (or ``trip-planner-app``)."""

from __future__ import annotations

import os
from datetime import date, timedelta

import pandas as pd
import pydeck as pdk
import streamlit as st

from trip_planner import __version__, exports
from trip_planner.expenses import CATEGORIES, Ledger, LedgerError, fmt, settle_up
from trip_planner.http import ProviderError
from trip_planner.planner import PACES, Services, TripPlan, TripRequest, build_plan
from trip_planner.providers import places, serpapi

# Categorical colours (validated palette, light mode), one per trip day in order.
DAY_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
DEMO = dict(origin="New York", destination="Paris", start=date(2026, 12, 14), end=date(2026, 12, 19))


def rgb(hex_color: str) -> list[int]:
    h = hex_color.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def services(demo: bool) -> Services:
    return Services.demo() if demo else Services.live()


# -- sidebar ---------------------------------------------------------------------------------
def sidebar() -> tuple[TripRequest | None, bool, bool]:
    st.sidebar.title("Trip Planner")
    has_key = bool(serpapi.api_key())
    demo = st.sidebar.toggle("Demo mode (offline sample data)", value=not has_key,
                             help="Demo mode replays recorded data for a New York to Paris trip. "
                                  "Turn it off to plan any trip; flights and hotels need SERPAPI_API_KEY.")
    if not demo and not has_key:
        st.sidebar.warning("No SERPAPI_API_KEY: places, weather, routes and budget still work; "
                           "flights and hotels will not be priced.")
    with st.sidebar.form("trip"):
        c1, c2 = st.columns(2)
        origin = c1.text_input("From", DEMO["origin"], disabled=demo)
        destination = c2.text_input("To", DEMO["destination"], disabled=demo)
        default_dates = (DEMO["start"], DEMO["end"]) if demo else (date.today() + timedelta(days=30), date.today() + timedelta(days=35))
        dates = st.date_input("Dates", default_dates, disabled=demo)
        c1, c2 = st.columns(2)
        adults = c1.number_input("Adults", 1, 12, 2)
        children = c2.number_input("Children", 0, 12, 0)
        c1, c2 = st.columns([3, 2])
        budget = c1.number_input("Total budget (0 = no limit)", 0, 1_000_000, 5200, step=100)
        currency = c2.selectbox("Currency", ["USD", "EUR", "GBP", "INR", "CAD", "AUD", "JPY", "SGD", "CHF"],
                                disabled=demo)
        interests = st.multiselect("Interests", list(places.INTERESTS), ["museums", "landmarks", "history"])
        pace = st.select_slider("Pace", list(PACES), "balanced")
        style = st.radio("Travel style", ["budget", "moderate", "luxury"], index=1, horizontal=True)
        with st.expander("More options"):
            radius = st.slider("Search radius for sights (km)", 2, 40, 8)
            cabin = st.selectbox("Cabin", list(serpapi.CLASSES))
            nonstop = st.checkbox("Nonstop flights only")
            car = st.checkbox("Rent a car")
            car_per_day = st.number_input("Rental quote per day (optional)", 0.0, 2000.0, 0.0)
            l100 = st.number_input("Car fuel use, litres per 100 km", 2.0, 25.0, 7.0)
            fuel = st.number_input("Local fuel price per litre (optional)", 0.0, 10.0, 0.0)
            st.caption("Daily allowances per person; 0 keeps the travel-style default.")
            food = st.number_input("Food", 0.0, 2000.0, 0.0)
            transport = st.number_input("Local transport", 0.0, 1000.0, 0.0)
            activities = st.number_input("Sights and activities", 0.0, 2000.0, 0.0)
        go = st.form_submit_button("Plan my trip", type="primary", width="stretch")
    if demo:
        st.sidebar.caption("Demo mode plans the recorded New York to Paris trip. Budget, interests, pace and "
                           "style still change the plan.")
    st.sidebar.caption(f"v{__version__} · data: Wikidata, Open-Meteo, OpenStreetMap, Frankfurter, OurAirports, "
                       "Google via SerpApi")
    if not go:
        return None, demo, False
    if not isinstance(dates, (tuple, list)) or len(dates) != 2:
        st.sidebar.error("Pick a start and an end date")
        return None, demo, False
    try:
        req = TripRequest(
            origin=DEMO["origin"] if demo else origin, destination=DEMO["destination"] if demo else destination,
            start=dates[0], end=dates[1], adults=int(adults), children=int(children),
            budget=float(budget) or None, currency="USD" if demo else currency,
            interests=interests or ["landmarks"], pace=pace, style=style, radius_km=float(radius), cabin=cabin,
            nonstop_only=nonstop, rent_car=car, car_per_day=car_per_day or None, litres_per_100km=l100,
            fuel_price=fuel or None, food_per_day=food or None, transport_per_day=transport or None,
            activities_per_day=activities or None)
    except ValueError as err:
        st.sidebar.error(str(err))
        return None, demo, False
    return req, demo, True


# -- maps --------------------------------------------------------------------------------------
def day_layers(plan: TripPlan, days: list[int]) -> list[pdk.Layer]:
    paths, points = [], []
    for i in days:
        d = plan.days[i]
        color = rgb(DAY_COLORS[i % len(DAY_COLORS)])
        if d.route and d.route.geometry:
            paths.append({"path": [list(c) for c in d.route.geometry], "color": color, "name": d.title})
        for n, s in enumerate(d.stops, 1):
            points.append({"lon": s.place.lon, "lat": s.place.lat, "color": color,
                           "name": f"{d.title} #{n}: {s.place.name}", "time": f"{s.arrive} to {s.leave}"})
    layers = [pdk.Layer("PathLayer", paths, get_path="path", get_color="color", width_min_pixels=3, pickable=True),
              pdk.Layer("ScatterplotLayer", points, get_position="[lon, lat]", get_fill_color="color",
                        get_line_color=[255, 255, 255], line_width_min_pixels=2, stroked=True,
                        radius_min_pixels=7, pickable=True)]
    if plan.hotel and plan.hotel.point:
        layers.append(pdk.Layer("ScatterplotLayer", [{"lon": plan.hotel.lon, "lat": plan.hotel.lat, "name": plan.hotel.name,
                                                      "time": "your hotel"}], get_position="[lon, lat]",
                                get_fill_color=[30, 30, 30], radius_min_pixels=9, pickable=True))
    return layers


def show_map(layers: list[pdk.Layer], lat: float, lon: float, zoom: float = 12, key: str | None = None) -> None:
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=pdk.ViewState(latitude=lat, longitude=lon, zoom=zoom),
                             tooltip={"text": "{name}\n{time}"}), key=key)


# -- tabs ----------------------------------------------------------------------------------------
def tab_overview(plan: TripPlan) -> None:
    b, cur = plan.budget, plan.request.currency
    cols = st.columns(4)
    cols[0].metric("Estimated total", exports.money(b.total if b else None, cur))
    if b and b.budget is not None:
        cols[1].metric("Budget left", exports.money(b.remaining, cur), delta="fits" if b.fits else "over budget",
                       delta_color="normal" if b.fits else "inverse")
    cols[2].metric("Flights", exports.money(plan.flight.price if plan.flight else None, cur))
    cols[3].metric("Hotel per night", exports.money(plan.hotel.nightly if plan.hotel else None, cur))
    if b:
        for note in b.notes:
            st.write(exports.clean(note))
        if b.choice and b.choice.reason:
            st.caption(exports.clean(b.choice.reason))

    st.subheader("All days on the map")
    used = [i for i, d in enumerate(plan.days) if d.stops]
    if used:
        center = plan.base
        show_map(day_layers(plan, used), center[0], center[1], 11.5, key="overview_map")
        st.markdown("  ".join(f"<span style='color:{DAY_COLORS[i % 8]}'>●</span> {plan.days[i].title}" for i in used),
                    unsafe_allow_html=True)

    if plan.weather:
        st.subheader("Weather")
        st.caption(plan.weather.note)
        st.dataframe(pd.DataFrame([{
            "Day": w.day, "Sky": w.summary, "Low °C": w.t_min, "High °C": w.t_max, "Rain mm": w.precip_mm,
            "Rain chance %": w.rain_chance} for w in plan.weather.days]), hide_index=True)


def tab_itinerary(plan: TripPlan) -> None:
    for i, d in enumerate(plan.days):
        n = len(d.stops)
        label = d.title + (f" · {n} stop{'s' if n > 1 else ''}" if n else " · travel")
        with st.expander(label, expanded=bool(d.stops) and i < 3):
            for n in d.notes:
                st.write("• " + exports.clean(n))
            if d.weather and d.stops:
                w = d.weather
                st.caption(f"{w.summary} {w.t_min:.0f} to {w.t_max:.0f} °C" if w.t_min is not None else w.summary)
            if d.stops:
                st.dataframe(pd.DataFrame([{
                    "Time": f"{s.arrive} to {s.leave}", "Place": s.place.name, "Type": s.place.category,
                    "Getting there": f"{s.mode}, {s.travel_min:.0f} min", "About": exports.clean(s.place.description),
                    "Wikipedia": s.place.wikipedia} for s in d.stops]), hide_index=True,
                    column_config={"Wikipedia": st.column_config.LinkColumn(display_text="read")})
                if d.lunch:
                    st.caption(f"Lunch {d.lunch}")
                if d.route:
                    st.caption(f"Route {d.route.distance_km:.1f} km" + (" (estimate)" if d.route.estimated else ""))
                show_map(day_layers(plan, [i]), *plan.base, 12.5, key=f"day_map_{i}")
    if plan.extras:
        st.subheader("More to see if you have time")
        for p in plan.extras:
            st.write(f"**{p.name}** ({p.category}, {p.distance_km:.1f} km from the centre): {exports.clean(p.description)}")


def tab_flights(plan: TripPlan) -> None:
    cur = plan.request.currency
    if not plan.flights or not plan.flights.options:
        st.info("No flight search results. " + " ".join(w for w in plan.warnings if "SerpApi" in w or "flight" in w.lower()))
        st.write("Airports near you: " + ", ".join(f"{a.iata} ({a.name}, {a.distance_km:.0f} km)" for a in plan.origin_airports))
        st.write("Airports near the destination: " + ", ".join(f"{a.iata} ({a.name}, {a.distance_km:.0f} km)" for a in plan.destination_airports))
        return
    fs = plan.flights
    if fs.price_level:
        st.caption(f"Google rates current prices as {fs.price_level}"
                   + (f"; typical range {fs.typical_range[0]:,.0f} to {fs.typical_range[1]:,.0f} {cur}" if fs.typical_range else ""))
    rows = [{"Chosen": "✓" if o is plan.flight else "", "Price": o.price, "Route": o.route, "Depart": o.depart,
             "Arrive": o.arrive, "Duration": o.duration, "Stops": o.stops, "Airlines": o.airlines,
             "CO2 kg": o.co2_kg} for o in fs.options]
    st.write("Select a row to plan around a different outbound flight.")
    event = st.dataframe(pd.DataFrame(rows), hide_index=True, on_select="rerun", selection_mode="single-row",
                         key="flight_table", column_config={"Price": st.column_config.NumberColumn(format=f"%.0f {cur}")})
    picked = event.selection.rows if event and hasattr(event, "selection") else []
    if picked and fs.options[picked[0]] is not plan.flight:
        st.session_state["flight_choice"] = picked[0]
        st.session_state["replan"] = True
        st.rerun()
    if plan.return_flight:
        st.write(f"**Return:** {exports._flight_line(plan.return_flight, cur, price=False)}")
    if fs.google_flights_url:
        st.link_button("Open in Google Flights", fs.google_flights_url)


def tab_hotels(plan: TripPlan) -> None:
    cur = plan.request.currency
    if not plan.hotels:
        st.info("No hotel search results. " + " ".join(w for w in plan.warnings if "SerpApi" in w))
        return
    rows = [{"Chosen": "✓" if h is plan.hotel else "", "Hotel": h.name, "Per night": h.nightly, "Total": h.total,
             "Rating": h.rating, "Reviews": h.reviews, "Stars": h.stars, "Free cancellation": h.free_cancellation,
             "Nearby": exports.clean("; ".join(h.nearby))} for h in plan.hotels]
    st.write("Select a row to plan around a different hotel.")
    event = st.dataframe(pd.DataFrame(rows), hide_index=True, on_select="rerun", selection_mode="single-row",
                         key="hotel_table", column_config={
                             "Per night": st.column_config.NumberColumn(format=f"%.0f {cur}"),
                             "Total": st.column_config.NumberColumn(format=f"%.0f {cur}")})
    picked = event.selection.rows if event and hasattr(event, "selection") else []
    if picked and plan.hotels[picked[0]] is not plan.hotel:
        st.session_state["hotel_choice"] = plan.hotels[picked[0]].name
        st.session_state["replan"] = True
        st.rerun()
    pts = [{"lon": h.lon, "lat": h.lat, "name": h.name, "time": f"{h.nightly:,.0f} {cur} a night",
            "color": rgb(DAY_COLORS[1]) if h is plan.hotel else rgb(DAY_COLORS[0])} for h in plan.hotels if h.point]
    if pts:
        show_map([pdk.Layer("ScatterplotLayer", pts, get_position="[lon, lat]", get_fill_color="color",
                            radius_min_pixels=8, pickable=True)], *plan.destination.point, 12, key="hotel_map")
        st.caption("Orange: chosen hotel. Blue: other options.")


def tab_getting_around(plan: TripPlan) -> None:
    if plan.transfer:
        t = plan.transfer
        st.subheader("Airport transfer")
        st.write(f"{t.distance_km:.0f} km, about {t.duration_min:.0f} min by car" + (" (estimate)" if t.estimated else ""))
        if t.geometry:
            show_map([pdk.Layer("PathLayer", [{"path": [list(c) for c in t.geometry], "name": "transfer", "time": ""}],
                                get_path="path", get_color=rgb(DAY_COLORS[0]), width_min_pixels=4, pickable=True)],
                     *plan.base, 10, key="transfer_map")
    st.subheader("Car rental")
    if not plan.request.rent_car:
        st.write("Turn on **Rent a car** under More options to get rental links, rental desks near the airport and fuel costs.")
        return
    for name, url in plan.rental_links.items():
        st.link_button(name, url)
    if plan.rental_desks:
        st.dataframe(pd.DataFrame([{"Desk": d.name, "Rating": d.rating, "Reviews": d.reviews, "Address": d.address,
                                    "Hours": d.hours} for d in plan.rental_desks]), hide_index=True)
    if plan.driving:
        dc = plan.driving
        st.write(f"Planned driving: {dc.distance_km:,.0f} km, {dc.fuel_litres:,.1f} litres"
                 + (f", about {dc.fuel_cost:,.2f} {dc.currency} of fuel" if dc.fuel_cost is not None
                    else ". Enter the local fuel price for the cost."))
    st.caption("Rental prices are not quoted here: no rental company offers a free quote API. Use the links for live prices "
               "and enter your quote under More options to include it in the budget.")


def tab_budget(plan: TripPlan) -> None:
    b = plan.budget
    if not b:
        return
    cur = b.currency
    rows = [{"Item": l.category, "Amount": round(l.amount, 2), "Detail": exports.clean(l.note)} for l in b.lines]
    local = plan.local_currency if plan.local_currency and plan.local_currency != cur else None
    if local and plan.to_local(1) is not None:
        for r in rows:
            r[f"In {local}"] = round(plan.to_local(r["Amount"]), 0)
    st.dataframe(pd.DataFrame(rows), hide_index=True,
                 column_config={"Amount": st.column_config.NumberColumn(format=f"%.0f {cur}")})
    if b.budget:
        used = min(b.total / b.budget, 1.0)
        st.progress(used, text=f"{b.total:,.0f} of {b.budget:,.0f} {cur} ({b.total / b.budget:.0%})")
    for n in b.notes:
        st.write(exports.clean(n))
    if b.cheapest and b.choice and b.cheapest.cost < b.choice.cost:
        st.caption(f"The cheapest flight and hotel together would cost {b.cheapest.cost:,.0f} {cur} "
                   f"({b.choice.cost - b.cheapest.cost:,.0f} less than the chosen pair).")
    st.caption("Food, local transport and activities are per-person daily allowances for the travel style; "
               "change them under More options.")
    if plan.restaurants:
        st.subheader("Restaurants near the hotel")
        st.dataframe(pd.DataFrame([{"Restaurant": r.name, "Type": r.kind, "Rating": r.rating, "Reviews": r.reviews,
                                    "Price": exports.clean(r.price)} for r in plan.restaurants]), hide_index=True)


def tab_ask(plan: TripPlan | None, demo: bool) -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        st.info("Set ANTHROPIC_API_KEY (and install the `ai` extra) to ask Claude to plan or adjust trips in plain words.")
        return
    from trip_planner.agent import TripAgent

    if "agent" not in st.session_state:
        try:
            st.session_state.agent = TripAgent(services(demo))
        except RuntimeError as err:
            st.error(str(err))
            return
    agent = st.session_state.agent
    for m in agent.messages:
        if isinstance(m["content"], str):
            st.chat_message(m["role"]).write(m["content"])
        elif m["role"] == "assistant":
            text = "\n".join(b["text"] for b in m["content"] if b["type"] == "text")
            if text:
                st.chat_message("assistant").write(text)
    question = st.chat_input("e.g. 5 days in Lisbon in May for two, under 3000 USD, we love food and history")
    if question:
        st.chat_message("user").write(question)
        with st.spinner("Planning"):
            answer = agent.ask(question)
        st.chat_message("assistant").write(answer)
        if agent.plan:
            st.session_state.plan = agent.plan


def tab_split() -> None:
    st.write("Track who paid for what during the trip and settle up with the fewest transfers.")
    names = st.text_input("Travellers (comma separated)", "Hrishi, Sam, Alex, Dev")
    try:
        ledger = st.session_state.get("ledger")
        members = [n.strip() for n in names.split(",") if n.strip()]
        if ledger is None or ledger.members != members:
            ledger = Ledger(members, "USD")
            st.session_state.ledger = ledger
    except LedgerError as err:
        st.error(str(err))
        return
    with st.form("expense", clear_on_submit=True):
        c1, c2, c3 = st.columns([1, 1, 2])
        payer = c1.selectbox("Paid by", ledger.members)
        amount = c2.text_input("Amount")
        what = c3.text_input("For")
        c1, c2 = st.columns(2)
        category = c1.selectbox("Category", CATEGORIES)
        among = c2.multiselect("Split among (empty = everyone)", ledger.members)
        if st.form_submit_button("Add expense"):
            try:
                ledger.add(payer, amount, what, category, among)
            except LedgerError as err:
                st.error(str(err))
    if ledger.expenses:
        st.dataframe(pd.DataFrame([{"Paid by": e.payer, "Amount": e.cents / 100, "For": e.description,
                                    "Category": e.category, "Split among": ", ".join(e.split_among) or "everyone"}
                                   for e in ledger.expenses]), hide_index=True)
        for d, c, cents in settle_up(ledger.balances()):
            st.write(f"**{d}** pays **{c}** {fmt(cents, ledger.currency)}")


# -- main ----------------------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(page_title="Trip Planner", page_icon="✈️", layout="wide")
    req, demo, submitted = sidebar()
    if submitted and req:
        st.session_state.request, st.session_state.demo = req, demo
        for key in ("flight_choice", "hotel_choice", "flight_table", "hotel_table"):
            st.session_state.pop(key, None)  # a new plan starts from the optimizer's choice
        st.session_state.replan = True
    if st.session_state.get("replan") and st.session_state.get("request"):
        st.session_state.replan = False
        with st.spinner("Finding flights, hotels, famous places, routes and weather"):
            try:
                st.session_state.plan = build_plan(st.session_state.request, services(st.session_state.demo),
                                                   flight_choice=st.session_state.get("flight_choice"),
                                                   hotel_choice=st.session_state.get("hotel_choice"))
            except (ProviderError, ValueError) as err:
                st.error(str(err))
    plan: TripPlan | None = st.session_state.get("plan")
    if plan is None:
        st.title("Plan a trip to anywhere")
        st.write("Flights, hotels, the famous places worth your time, day-by-day routes, weather, car rental and a "
                 "budget that adds up. Fill in the trip on the left and press **Plan my trip**.")
        tabs = st.tabs(["Ask Claude", "Split costs"])
        with tabs[0]:
            tab_ask(None, demo)
        with tabs[1]:
            tab_split()
        return

    r = plan.request
    st.title(f"{plan.destination.label}")
    st.caption(f"{r.start:%a %d %b %Y} to {r.end:%a %d %b %Y} · from {plan.origin.label} · {r.adults} adults"
               + (f", {r.children} children" if r.children else "") + f" · {r.style} · {r.pace}")
    if plan.sample_data:
        st.warning("Demo mode: flights, hotels, restaurants and rental desks are illustrative samples with fictional "
                   "names. Places, weather, routes and exchange rates are real recorded data.")
    for w in plan.warnings:
        st.info(exports.clean(w))
    c1, c2, c3 = st.columns(3)
    c1.download_button("Download plan (Markdown)", exports.markdown(plan), "trip-plan.md", "text/markdown")
    c2.download_button("Add to calendar (.ics)", exports.ics(plan), "trip-plan.ics", "text/calendar")
    c3.download_button("Plan data (JSON)", exports.to_json(plan), "trip-plan.json", "application/json")

    tabs = st.tabs(["Overview", "Itinerary", "Flights", "Hotels", "Getting around", "Budget", "Ask Claude", "Split costs"])
    with tabs[0]:
        tab_overview(plan)
    with tabs[1]:
        tab_itinerary(plan)
    with tabs[2]:
        tab_flights(plan)
    with tabs[3]:
        tab_hotels(plan)
    with tabs[4]:
        tab_getting_around(plan)
    with tabs[5]:
        tab_budget(plan)
    with tabs[6]:
        tab_ask(plan, st.session_state.get("demo", demo))
    with tabs[7]:
        tab_split()


def run() -> None:  # entry point for the ``trip-planner-app`` script
    import sys
    from pathlib import Path

    from streamlit.web import cli as stcli

    sys.argv = ["streamlit", "run", str(Path(__file__).resolve())]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
