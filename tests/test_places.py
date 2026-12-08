import json
from importlib import resources

import pytest

from trip_planner.http import FixtureHttp
from trip_planner.providers import places


def recorded(city):
    path = resources.files("trip_planner").joinpath(f"data/demo/{city}.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    return next(e["body"] for e in data["entries"] if e["host"] == "query.wikidata.org")


PARIS = (48.85341, 2.3488)
KYOTO = (35.02107, 135.75385)


@pytest.fixture(scope="module")
def paris():
    return {p.name: p for p in places.parse_bindings(recorded("paris"), PARIS)}


@pytest.fixture(scope="module")
def kyoto():
    return {p.name: p for p in places.parse_bindings(recorded("kyoto"), KYOTO)}


def test_famous_sights_are_kept_with_the_right_category(paris):
    assert paris["Eiffel Tower"].category == "landmarks"
    assert paris["Louvre Museum"].category == "museums"
    assert paris["Notre-Dame de Paris"].category == "religious"
    assert paris["Père Lachaise Cemetery"].category == "history"
    assert paris["Montmartre"].category == "neighborhoods"
    assert paris["Jardin du Luxembourg"].category == "nature"
    assert paris["Stade de France"].category == "sports"


def test_non_places_are_dropped(paris):
    for name in ["Paris", "French", "UNESCO", "2024 Summer Olympics", "Paris Commune", "Boulogne-Billancourt",
                 "1st arrondissement of Paris", "Venus de Milo", "Bastille", "Tuileries Palace", "Paris Métro",
                 "Gare du Nord", "Louis Vuitton", "Storming of the Bastille", "2019 fire at Notre-Dame de Paris",
                 "University of Paris", "National Assembly", "Marne"]:
        assert name not in paris, name


def test_mixed_types_resolve_to_the_attraction(paris):
    # "university museum" is a museum, "event venue" with a museum description is a museum.
    assert paris["Musée des Arts et Métiers"].category == "museums"
    assert paris["Grand Palais"].category == "museums"
    # Seen from outside only: kept but ranked lower.
    assert paris["Élysée Palace"].weight < 1


def test_classification_works_outside_europe(kyoto):
    assert kyoto["Kiyomizu-dera"].category == "religious"
    assert kyoto["Fushimi Inari-taisha"].category == "religious"
    assert kyoto["Nijō Castle"].category == "history"
    assert kyoto["Bamboo Forest"].category == "nature"
    assert kyoto["Gion"].category == "neighborhoods"
    for name in ["Kyoto", "Kyoto Prefecture", "Kyoto University", "Fushimi-ku", "Kyōto Station",
                 "Hōgen rebellion", "Heian-kyō", "Historic Monuments of Ancient Kyoto", "Intelligent Systems"]:
        assert name not in kyoto, name


@pytest.mark.parametrize("types,expected", [
    (["war memorial"], "history"),
    (["destroyed building or structure", "palace"], None),
    (["statue", "archaeological artefact"], None),
    (["commune of France"], None),
    (["Buddhist temple", "Japanese garden"], "religious"),
    (["archives", "library"], None),  # "arch" must not match "archives"
])
def test_classify_rules(types, expected):
    assert places.classify(types)[0] == expected


def test_interests_reorder_places_of_similar_fame(paris):
    pool = list(paris.values())
    default = [p.name for p in places.rank(pool, ["landmarks"])[:5]]
    nature = [p.name for p in places.rank(pool, ["nature"])[:8]]
    assert "Eiffel Tower" in default
    assert "Jardin du Luxembourg" in nature and "Jardin du Luxembourg" not in default


def test_select_keeps_variety(paris):
    picks = places.select(list(paris.values()), 10, ["museums"])
    # max_share 0.4: at most 4 of 10 from one category, unless only that interest... which is the case here.
    assert sum(p.category == "museums" for p in picks) >= 5
    mixed = places.select(list(paris.values()), 10, ["museums", "landmarks"])
    assert max(sum(p.category == c for p in mixed) for c in {p.category for p in mixed}) <= 4


def test_threshold_relaxes_for_small_places():
    class Http(FixtureHttp):
        def __init__(self):
            self.calls = []
            self.sample_data = False

        def get_json(self, url, params=None, headers=None, ttl=0):
            self.calls.append(params["query"])
            rows = recorded("kyoto")["results"]["bindings"]
            if "FILTER(?sitelinks >= 15)" in params["query"]:
                rows = rows[:5]  # a small town: too few famous items at the default threshold
            return {"results": {"bindings": rows}}

    http = Http()
    found = places.famous_places(http, *KYOTO, radius_km=10)
    assert len(http.calls) == 2 and "FILTER(?sitelinks >= 5)" in http.calls[1]
    assert len(found) > 12
