"""Famous places near a destination, from Wikidata (no key).

One SPARQL query returns every Wikidata item with coordinates inside the search
radius, along with:

* ``sitelinks``: how many Wikipedia language editions have an article on it. This is
  the popularity signal. The Eiffel Tower has about 190, a neighbourhood church 10.
  It works the same way in Paris, Kyoto or Cusco, which page-view counts do not.
* its types (P31 "instance of"), used to tell a cathedral from a commune, a war or a
  university, and to map each place to a traveller interest,
* the English Wikipedia article and a Commons image for the UI.

Wikidata asks clients to send a descriptive User-Agent and to cache results;
both happen in :mod:`trip_planner.http`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

from ..geo import haversine_km
from ..http import Http, ProviderError

SPARQL_URL = "https://query.wikidata.org/sparql"

# Interest -> words that, found in a Wikidata type label, put a place in that interest.
# Order matters: the first matching interest becomes the place's main category.
INTEREST_KEYWORDS: dict[str, tuple[str, ...]] = {
    "museums": ("museum", "art gallery", "gallery", "cultural center", "cultural centre", "science center",
                "aquarium", "planetarium"),
    "religious": ("cathedral", "basilica", "church", "chapel", "temple", "shrine", "mosque", "synagogue",
                  "monastery", "abbey", "pagoda", "stupa", "gurdwara", "convent"),
    "history": ("castle", "palace", "fort", "fortress", "citadel", "ruins", "archaeological site", "mausoleum",
                "cemetery", "memorial", "historic site", "heritage site", "amphitheatre", "amphitheater",
                "city wall", "city gate", "gosho"),
    "landmarks": ("landmark", "tower", "triumphal arch", "arch", "monument", "bridge", "skyscraper",
                  "observation", "fountain", "square", "plaza", "avenue", "boulevard", "promenade",
                  "lighthouse", "building complex", "statue", "colossal"),
    "neighborhoods": ("neighborhood", "neighbourhood", "quarter", "old town", "historic district",
                      "hanamachi", "chinatown"),
    "nature": ("park", "garden", "forest", "mountain", "hill", "beach", "lake", "waterfall", "island",
               "bamboo grove", "nature reserve", "national park", "botanical garden", "zoo", "valley",
               "canyon", "viewpoint", "cliff", "volcano", "bay"),
    "entertainment": ("opera house", "theatre", "theater", "cabaret", "music venue", "concert hall",
                      "amusement park", "theme park", "casino"),
    "sports": ("stadium", "arena", "racecourse", "velodrome", "sports venue"),
    "shopping": ("market", "bazaar", "shopping centre", "shopping center", "shopping mall",
                 "department store", "shopping street"),
}

# Words in a description that rescue an item whose types are too specific to match,
# e.g. the Grand Palais ("event venue") described as a "museum in Paris".
DESCRIPTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "museums": ("museum", "gallery"),
    "religious": ("cathedral", "basilica", "church", "temple", "shrine", "mosque"),
    "history": ("castle", "palace", "fortress", "ruins"),
    "landmarks": ("monument", "tower", "bridge", "landmark"),
    "nature": ("park", "garden", "beach", "waterfall"),
    "shopping": ("market",),
}

# A type label that matches one of these, and no interest keyword, rules the item out:
# places that no longer exist, objects kept inside a museum, administrative areas,
# institutions and companies.
EXCLUDE_KEYWORDS = ("destroyed", "demolished", "former", "defunct", "artefact", "artifact", "painting",
                    "group of structures", "commune", "ward of", "municipal", "municipality",
                    "arrondissement", "prefecture", "department of", "region of", "province", "county",
                    "university", "school", "college", "station", "airport", "legislature", "assembly",
                    "fashion house", "brand", "company", "business", "organization", "organisation")

# Type labels that describe events or periods rather than places.
EVENT_WORDS = ("war", "battle", "attack", "massacre", "incident", "rebellion", "revolution", "coup",
               "treaty", "conference", "election", "season", "tournament", "edition", "olympic", "fire",
               "siege", "period", "agreement", "scandal", "affair", "historical event", "shooting",
               "genocide", "storming", "insurgency", "regime")


# Famous but usually seen only from outside (official residences, offices): ranked lower.
DEMOTE_TYPES = ("official residence", "office building", "government building")


def _pattern(words: tuple[str, ...]) -> re.Pattern:
    # Whole words, allowing a plural ("arch" matches "arches" but not "archives").
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")(?:e?s)?\b", re.I)


_INTEREST_RE = {k: _pattern(v) for k, v in INTEREST_KEYWORDS.items()}
_DESCRIPTION_RE = {k: _pattern(v) for k, v in DESCRIPTION_KEYWORDS.items()}
_ANY_INTEREST_RE = _pattern(tuple(w for ws in INTEREST_KEYWORDS.values() for w in ws))
_EXCLUDE_RE = _pattern(EXCLUDE_KEYWORDS)
_EVENT_RE = _pattern(EVENT_WORDS)
_DEMOTE_RE = _pattern(DEMOTE_TYPES)

# Typical visit length in hours, by interest. Planning assumptions, shown in the UI.
VISIT_HOURS = {"museums": 2.5, "religious": 0.75, "history": 1.5, "landmarks": 1.0, "nature": 1.5,
               "neighborhoods": 2.0, "entertainment": 2.0, "shopping": 1.0, "sports": 1.0}

# How much a category counts toward sightseeing when the traveller did not ask for it.
# A national stadium is famous but rarely a stop on a first visit.
CATEGORY_WEIGHT = {"sports": 0.6, "entertainment": 0.85}
INTERESTS = tuple(INTEREST_KEYWORDS)
INDOOR = {"museums", "religious", "entertainment", "shopping"}


@dataclass
class Place:
    qid: str
    name: str
    description: str
    lat: float
    lon: float
    sitelinks: int
    category: str
    interests: list[str] = field(default_factory=list)
    wikipedia: str = ""
    image: str = ""
    distance_km: float = 0.0
    score: float = 0.0
    weight: float = 1.0  # below 1 for places usually seen only from outside

    @property
    def point(self) -> tuple[float, float]:
        return (self.lat, self.lon)

    @property
    def indoor(self) -> bool:
        return self.category in INDOOR

    @property
    def visit_hours(self) -> float:
        hours = VISIT_HOURS.get(self.category, 1.0)
        if self.category == "museums" and self.sitelinks >= 100:
            hours = 3.0  # the Louvres of the world need longer
        return hours

    def thumbnail(self, width: int = 400) -> str:
        if not self.image:
            return ""
        return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(self.image)}?width={width}"

    def to_dict(self) -> dict:
        return {"qid": self.qid, "name": self.name, "description": self.description, "lat": self.lat,
                "lon": self.lon, "sitelinks": self.sitelinks, "category": self.category,
                "interests": self.interests, "wikipedia": self.wikipedia, "image": self.image,
                "distance_km": self.distance_km, "score": round(self.score, 3), "weight": self.weight}


def build_query(lat: float, lon: float, radius_km: float, min_sitelinks: int, limit: int = 400) -> str:
    return f"""SELECT ?item ?itemLabel ?itemDescription ?lat ?lon ?sitelinks ?article ?image (GROUP_CONCAT(DISTINCT ?typeLabel; separator="|") AS ?types) WHERE {{
  SERVICE wikibase:around {{
    ?item wdt:P625 ?coord .
    bd:serviceParam wikibase:center "Point({lon} {lat})"^^geo:wktLiteral .
    bd:serviceParam wikibase:radius "{radius_km:g}" .
  }}
  ?item wikibase:sitelinks ?sitelinks .
  FILTER(?sitelinks >= {min_sitelinks})
  OPTIONAL {{ ?item wdt:P31 ?type . ?type rdfs:label ?typeLabel . FILTER(LANG(?typeLabel) = "en") }}
  OPTIONAL {{ ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> . }}
  OPTIONAL {{ ?item wdt:P18 ?image . }}
  BIND(geof:latitude(?coord) AS ?lat)
  BIND(geof:longitude(?coord) AS ?lon)
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}
GROUP BY ?item ?itemLabel ?itemDescription ?lat ?lon ?sitelinks ?article ?image
ORDER BY DESC(?sitelinks)
LIMIT {limit}"""


def classify(types: list[str], description: str = "") -> tuple[str | None, list[str]]:
    """Main category and all matching interests for a Wikidata item, or (None, []) to skip it."""
    for t in types:
        if _ANY_INTEREST_RE.search(t):
            continue  # "university museum" is a museum, "war memorial" a memorial
        if _EXCLUDE_RE.search(t) or _EVENT_RE.search(t):
            return None, []
    matches = [k for k, rx in _INTEREST_RE.items() if any(rx.search(t) for t in types)]
    if not matches:
        head = description.split(" in ")[0]
        if _EVENT_RE.search(head):
            return None, []
        matches = [k for k, rx in _DESCRIPTION_RE.items() if rx.search(description)]
    if not matches:
        return None, []
    return matches[0], matches


def parse_bindings(data: dict, center: tuple[float, float]) -> list[Place]:
    seen: set[str] = set()
    places: list[Place] = []
    for b in data.get("results", {}).get("bindings", []):
        value = lambda k: b.get(k, {}).get("value", "")  # noqa: E731
        qid = value("item").rsplit("/", 1)[-1]
        if not qid or qid in seen:
            continue  # several images give several rows for one item
        seen.add(qid)
        name = value("itemLabel")
        if not name or re.fullmatch(r"Q\d+", name):
            continue  # no English label
        types = [t for t in value("types").split("|") if t]
        category, interests = classify(types, value("itemDescription"))
        if category is None:
            continue
        lat, lon = float(value("lat")), float(value("lon"))
        article = value("article")
        places.append(Place(
            qid=qid, name=name, description=value("itemDescription"), lat=lat, lon=lon,
            sitelinks=int(value("sitelinks") or 0), category=category, interests=interests,
            wikipedia=article, image=unquote(value("image").rsplit("/", 1)[-1]) if value("image") else "",
            distance_km=round(haversine_km(center, (lat, lon)), 2),
            weight=0.6 if any(_DEMOTE_RE.search(t) for t in types) else 1.0,
        ))
    return _drop_duplicates(places)


def _drop_duplicates(places: list[Place]) -> list[Place]:
    """Remove near-duplicates: two items within 60 m where one name contains the other."""
    kept: list[Place] = []
    for p in sorted(places, key=lambda p: -p.sitelinks):
        dup = any(haversine_km(p.point, q.point) < 0.06 and (p.name.lower() in q.name.lower() or q.name.lower() in p.name.lower())
                  for q in kept)
        if not dup:
            kept.append(p)
    return kept


def famous_places(http: Http, lat: float, lon: float, radius_km: float = 8.0, min_sitelinks: int = 15,
                  limit: int = 400) -> list[Place]:
    """Visitable, well-known places within ``radius_km``, most famous first.

    Big cities have hundreds of items above 15 sitelinks; small towns may have only
    a handful, so the threshold is relaxed automatically when too few remain.
    """
    places: list[Place] = []
    for threshold in (min_sitelinks, 5, 2):
        data = http.get_json(SPARQL_URL, {"query": build_query(lat, lon, radius_km, threshold, limit), "format": "json"},
                             headers={"Accept": "application/sparql-results+json"}, ttl=14 * 86400)
        places = parse_bindings(data, (lat, lon))
        if len(places) >= 12 or threshold <= 2:
            break
    if not places:
        raise ProviderError("Wikidata has no well-known places with coordinates near this destination. "
                            "Try a larger search radius.")
    return places


def rank(places: list[Place], interests: list[str] | None = None, max_km: float | None = None) -> list[Place]:
    """Score places by fame, boosted for the traveller's interests and lightly penalised for distance.

    score = sqrt(sitelinks) x interest factor x place weight / (1 + distance_km / 15)

    The square root keeps world-famous places on top (the Eiffel Tower's 193 sitelinks
    score 13.9, a local church's 20 score 4.5) while letting interests reorder places of
    similar fame. The interest factor is 1.4 when the place matches a chosen interest,
    otherwise the category's sightseeing weight (1.0 for most, lower for stadiums).
    """
    wanted = set(interests or [])
    ranked = []
    for p in places:
        if max_km is not None and p.distance_km > max_km:
            continue
        if wanted and wanted.intersection(p.interests):
            boost = 1.4
        else:
            boost = CATEGORY_WEIGHT.get(p.category, 1.0)
        p.score = math.sqrt(p.sitelinks) * boost * p.weight / (1 + p.distance_km / 15)
        ranked.append(p)
    return sorted(ranked, key=lambda p: (-p.score, p.name))


def select(places: list[Place], count: int, interests: list[str] | None = None,
           max_share: float = 0.4) -> list[Place]:
    """Pick ``count`` places by score while keeping variety.

    No single category may take more than ``max_share`` of the picks unless the
    traveller chose only that interest; skipped places are used to fill up at the end.
    """
    ranked = rank(places, interests)
    only_one = interests is not None and len(set(interests)) == 1
    limit = count if only_one else max(2, math.ceil(count * max_share))
    picks: list[Place] = []
    overflow: list[Place] = []
    per_cat: dict[str, int] = {}
    for p in ranked:
        if len(picks) >= count:
            break
        if per_cat.get(p.category, 0) >= limit:
            overflow.append(p)
            continue
        picks.append(p)
        per_cat[p.category] = per_cat.get(p.category, 0) + 1
    for p in overflow:
        if len(picks) >= count:
            break
        picks.append(p)
    return picks
