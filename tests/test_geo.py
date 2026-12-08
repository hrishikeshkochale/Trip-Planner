import itertools
import random

import pytest

from trip_planner.geo import balanced_clusters, distance_matrix, haversine_km, order_stops, path_length


def test_haversine_paris_london():
    # Notre-Dame to Big Ben is about 340 km as the crow flies.
    assert haversine_km((48.853, 2.3498), (51.5007, -0.1246)) == pytest.approx(341, abs=3)
    assert haversine_km((10, 10), (10, 10)) == 0


def test_clusters_are_balanced_and_compact():
    rng = random.Random(1)
    # Three tight groups of five points around three centres.
    centres = [(48.85, 2.30), (48.86, 2.36), (48.89, 2.34)]
    pts = [(c[0] + rng.uniform(-0.004, 0.004), c[1] + rng.uniform(-0.004, 0.004)) for c in centres for _ in range(5)]
    groups = balanced_clusters(pts, 3)
    assert sorted(len(g) for g in groups) == [5, 5, 5]
    assert sorted(sorted(g) for g in groups) == [list(range(0, 5)), list(range(5, 10)), list(range(10, 15))]


def test_clusters_respect_capacities():
    pts = [(48.85 + i * 0.001, 2.35) for i in range(7)]
    groups = balanced_clusters(pts, sizes=[1, 3, 3])
    assert [len(g) for g in groups] == [1, 3, 3]
    assert sorted(i for g in groups for i in g) == list(range(7))


def test_clusters_with_more_groups_than_points():
    groups = balanced_clusters([(0.0, 0.0), (0.0, 0.01)], sizes=[1, 1, 1])
    assert sorted(i for g in groups for i in g) == [0, 1]


@pytest.mark.parametrize("seed", range(5))
def test_order_stops_matches_brute_force_on_small_cases(seed):
    rng = random.Random(seed)
    pts = [(rng.uniform(48.8, 48.9), rng.uniform(2.25, 2.4)) for _ in range(6)]
    dist = distance_matrix(pts)
    order = order_stops(dist, start=0, round_trip=True)
    best = min(path_length(p, dist, 0, True) for p in itertools.permutations(range(1, 6)))
    assert sorted(order) == [1, 2, 3, 4, 5]
    # Nearest neighbour + 2-opt is a heuristic; on 5 stops it should be within 10% of optimal.
    assert path_length(order, dist, 0, True) <= best * 1.10 + 1e-9
