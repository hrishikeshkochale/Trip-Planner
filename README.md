# Trip Planner

Plan a trip to anywhere in the world in one step: real flights and hotels, the famous
places worth your time, a day-by-day itinerary with walking routes, the weather for your
dates, getting from the airport, car rental, and a budget that adds up. Use it from a
Streamlit app, the command line, or by describing the trip to Claude in plain words.

```
trip-planner plan --from "New York" --to Paris --depart 2026-12-14 --return 2026-12-19 \
                  --adults 2 --budget 5200 --interests museums,landmarks,history
```

| | |
|---|---|
| **Flights** | Live Google Flights results via SerpApi: price, stops, duration, CO2, Google's price verdict. Searches every airport near both cities at once (LGA, EWR and JFK for New York; ITM, UKB and KIX for Kyoto, which has no airport). |
| **Hotels** | Live Google Hotels results: nightly and total price, rating, stars, free cancellation, what is nearby. |
| **Famous places** | Every Wikidata item near the destination, ranked by how many Wikipedia languages cover it, filtered to things you can visit and matched to your interests. Works the same in Paris, Kyoto or Cusco. |
| **Itinerary** | Places grouped into one compact area per day, rainy days given the indoor sights, each day ordered as a short loop from the hotel, then timed with real walking routes, lunch and the right start on arrival and departure days. |
| **Weather** | The daily forecast inside 16 days; further out, the average of the same dates over the last three years, labelled as such. |
| **Getting around** | Routed airport transfer, rental desk listings near the arrival airport, prefilled rental searches, and fuel cost from the actual driving distance. |
| **Budget** | Flight and hotel chosen together to fit what is left after daily costs, scored for comfort against price by travel style. If nothing fits, the shortfall and what to change. |
| **Exports** | Markdown plan, JSON, and an `.ics` calendar with every flight and stop in the right time zones. |
| **Ask Claude** | Claude plans or adjusts trips through the same tools, so every number it quotes comes from a live result. |
| **Split costs** | The original feature: who paid what during the trip and the fewest transfers to settle up. |

![Flights tab: options from every nearby airport, the optimizer's pick, Google's price verdict](docs/flights.png)

![Budget tab: every cost line in your currency and the local one, against the budget](docs/budget.png)

## Try it in one minute (no keys)

```bash
pip install -e ".[app]"
trip-planner plan --demo --from "New York" --to Paris --depart 2026-12-14 --return 2026-12-19 --budget 5200
streamlit run src/trip_planner/app.py        # demo mode is on when no SerpApi key is set
```

Demo mode replays data recorded on 2026-12-07: the places, weather, routes and exchange
rates are real responses; the flights, hotels, restaurants and rental desks are samples
with fictional names (there is no way to record a priced search without an account key).
The output is in [`examples/paris-demo/`](examples/paris-demo/plan.md).

## Plan real trips

| Data | Source | Key |
|---|---|---|
| Cities, time zones | Open-Meteo geocoding (GeoNames) | none |
| Airports | OurAirports (bundled, 3,245 airports with scheduled service) | none |
| Famous places | Wikidata SPARQL | none |
| Weather | Open-Meteo forecast and historical archive | none |
| Routes | OpenStreetMap via routing.openstreetmap.de (OSRM car, foot, bike) | none |
| Exchange rates | Frankfurter (European Central Bank) | none |
| Flights, hotels, restaurants, rental desks | Google via SerpApi | `SERPAPI_API_KEY` (free: 250 searches a month) |
| Natural-language planning | Claude | `ANTHROPIC_API_KEY` |

```bash
pip install -e ".[app,ai]"
export SERPAPI_API_KEY=...        # https://serpapi.com, free plan
export ANTHROPIC_API_KEY=...      # optional, for "Ask Claude"
streamlit run src/trip_planner/app.py
```

Without a SerpApi key everything else still works and the budget says which parts are
not priced. A full plan uses four SerpApi searches (flights, return flights, hotels,
restaurants; plus one for rental desks with a car). Every response is cached on disk
(`~/.cache/trip-planner`, API keys never stored), so re-running a plan is free.

### Command line

```bash
trip-planner plan --from LHR --to "Kyoto" --depart 2027-04-02 --return 2027-04-09 --adults 2 \
    --budget 6000 --currency GBP --interests religious,nature,neighborhoods --pace relaxed \
    --md kyoto.md --ics kyoto.ics
trip-planner plan --from Chicago --to Reykjavik --depart 2027-06-10 --return 2027-06-15 \
    --car --car-per-day 85 --fuel-price 330 --style budget       # fuel price in ISK per litre
trip-planner places Rome --interests history,religious --limit 10
trip-planner flights "San Francisco" Tokyo 2027-03-01 --return 2027-03-10 --adults 2 --nonstop
trip-planner hotels Lisbon 2027-05-01 2027-05-05 --max-price 180 --sort rating
trip-planner weather Bali 2027-08-01 2027-08-07
trip-planner drive Munich Salzburg --fuel-price 1.75
trip-planner convert 1200 USD INR
trip-planner ask "Four days in Barcelona from Boston in late May for two, under 4000 dollars, we love food and architecture"
trip-planner split new trip.json --members Hrishi,Sam,Alex,Dev
trip-planner split add trip.json Hrishi 400 "Groceries" --category food
```

An upper-case three-letter code (`LHR`) means that airport; anything else is geocoded,
and "Paris, Texas" or "Paris, US" picks the right Paris.

## How it works

```mermaid
flowchart LR
    A[Origin, destination, dates, budget, interests, pace, style] --> B[Geocode + nearest airports]
    B --> C[Weather]
    B --> D[Wikidata places<br/>classify, rank]
    B --> E[Flights]
    E --> F[Hotels from the usual arrival date]
    D --> G[Sights centre]
    F --> H[Budget optimizer<br/>flight + hotel pair]
    G --> H
    E --> H
    H --> I[Return flights, airport transfer]
    I --> J[Day windows from flight times and pace]
    C --> K[Cluster places per day<br/>rain-aware assignment]
    J --> K
    K --> L[Order stops 2-opt, real walking routes, schedule]
    L --> M[Markdown, JSON, ICS, app, Claude]
```

Everything external goes through one small HTTP layer (`http.py`) that sends a proper
User-Agent, retries rate limits, caches responses, and can be swapped for recorded
fixtures. The planner code is identical online, cached and offline.

**Which places count as famous.** One SPARQL query returns every Wikidata item with
coordinates inside the search radius, with its number of sitelinks (Wikipedia language
editions that cover it) and its types. Sitelinks are a popularity signal that works in
any country: the Eiffel Tower has 193, while most neighbourhood churches have fewer than 15. Types decide what
is visitable: a type that names an attraction (museum, cathedral, shrine, castle, park,
tower, market...) keeps the item, one that names a commune, university, station, company,
event or a destroyed building drops it. "University museum" stays (it is a museum),
"archaeological artefact" goes (it is inside a museum), and the Grand Palais, typed only
as an event venue, is rescued by its description. Small towns with few famous items get
an automatically relaxed threshold.

**Ranking.** `score = sqrt(sitelinks) x interest x weight / (1 + km / 15)`. The square
root keeps world-famous places on top while letting interests (x1.4) reorder places of
similar fame. Stadiums and official residences count less unless asked for. No category
may take more than 40% of the picks unless it is the only interest.

**Days.** Each day gets a sightseeing window from the pace (relaxed 5 h, balanced 6.5 h,
packed 8.5 h). The arrival day starts after landing, the transfer and an hour to check
in; an overnight flight makes the first day a travel day; the departure day ends three
hours before the flight. The window decides how many stops a day can hold.

**Clustering.** Picked places are split into one group per usable day by capacitated
k-means (farthest-point seeding, points with the strongest preference choose first,
each group capped at that day's capacity), so a day stays in one part of town. Groups
are then matched to days so that days with rain likely get the most indoor sights.

**Order and timing.** Each day is a loop from the hotel: nearest neighbour, then 2-opt
(within 10% of the brute-force optimum in the tests). Legs up to 2.5 km are walked
(routed on OpenStreetMap footpaths); longer ones go by transit or, with a rental car, by
road. Lunch goes in the first gap after 12:15, or before a long visit that would run past
14:30. A day that runs over drops its least important stop; a day with spare time takes
another famous place close to its stops.

**Budget.** Daily costs (food, local transport, admissions) are per-person allowances by
travel style, converted to your currency, plus 8% contingency. The money left is what the
flight and hotel can use: every pair that fits is scored on comfort (hotel rating, stars,
distance to the day's sights, free cancellation; flight stops and duration) minus a price
penalty that is strong for budget travel and weak for luxury. If no pair fits, the
cheapest pair is shown with the shortfall. Hotels are searched from the date most flights
arrive, so an overnight flight does not pay for an empty room.

**Car.** Rental companies have no free quote API, so the planner never invents a rental
price. It routes the transfer and the day's driving legs, turns the distance into litres
(and money when you enter the local fuel price), lists rental desks near the arrival
airport, and adds your own quote to the budget if you enter one.

## What is real and what is assumed

| Real data | Planning assumptions (shown in the plan, editable) |
|---|---|
| Flight and hotel prices (live, whole party, as Google shows them) | Food, transport and activity allowances per person per day by travel style |
| Places, popularity and descriptions | Visit length by category (museum 2.5 h, landmark 1 h, ...) |
| Walking and driving routes, transfer time | Transit speed for long hops (18 km/h plus 8 min wait) |
| Forecast or historical weather | 3 hours at the airport before departure |
| Exchange rates | Car fuel use 7 L/100 km unless you change it |

Limits worth knowing: opening hours and admission prices are not available for free
worldwide, so the plan does not check them; Wikidata knows a place exists, not whether
it is open on your dates. Frankfurter covers about 30 currencies; for others the plan
stays in your home currency. The free routing servers ask for fair use, so the planner
asks for one route per day and caches it.

## Tests

```bash
pip install -e ".[dev]"
pytest -q          # 120 tests, offline, about 2 seconds
```

The tests run on real responses recorded from each provider (in
`src/trip_planner/data/demo/`), so they check the actual parsing and planning rather
than mocks. They cover place classification on Paris and Kyoto data, ranking and
variety, clustering capacities and the 2-opt quality against brute force, travel-day
windows for overnight flights, rain-aware day assignment, the budget optimizer (fits,
style, shortfall, distance), ICS validity (line folding, time zones), the Claude tool
loop with a fake client, every CLI command, and the Streamlit app end to end.

## Project layout

```
src/trip_planner/
  planner.py       the whole plan: request, day windows, clustering, scheduling
  budget.py        daily allowances, flight and hotel optimizer
  geo.py           haversine, capacitated clustering, nearest neighbour + 2-opt
  http.py          cached HTTP client and offline fixture replay
  providers/       geocode, airports, places, weather, currency, routing, serpapi, cars
  agent.py         Claude tool-use agent
  exports.py       Markdown, JSON, iCalendar
  expenses.py      group expense split and settle-up
  cli.py, app.py   command line and Streamlit app
  data/            airports.csv and recorded demo data
tests/             120 offline tests
examples/          a full demo plan in every export format
legacy/            the original v1 notebook
```

## History

* **v1** (notebook): a Colorado trip, interest ideas and a four-way expense split.
* **v3** (this version): plans a whole trip anywhere, with live prices, real routes and
  an AI planner. The expense split from v1 lives on in `expenses.py`.

## License

Code: MIT (see `LICENSE`). Bundled airport data is from OurAirports (public domain); recorded demo data keeps its sources' terms (Wikidata CC0, Open-Meteo CC BY 4.0, OpenStreetMap ODbL).
