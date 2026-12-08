"""Geometry helpers: distances, grouping places into days and ordering a day's stops.

Everything works on (lat, lon) pairs in degrees. Distances are great-circle
(haversine) kilometres; the planner later replaces them with real routed
distances where a routing service is reachable.
"""

from __future__ import annotations

import math
from typing import Sequence

Point = tuple[float, float]
EARTH_RADIUS_KM = 6371.0088


def haversine_km(a: Point, b: Point) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def centroid(points: Sequence[Point]) -> Point:
    if not points:
        raise ValueError("centroid of no points")
    return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))


def _project(points: Sequence[Point]) -> list[tuple[float, float]]:
    """Equirectangular projection to kilometres; accurate enough within a city."""
    lat0 = math.radians(centroid(points)[0])
    k = math.pi * EARTH_RADIUS_KM / 180
    return [(p[1] * k * math.cos(lat0), p[0] * k) for p in points]


def balanced_clusters(points: Sequence[Point], k: int | None = None, iterations: int = 30,
                      sizes: Sequence[int] | None = None) -> list[list[int]]:
    """Split points into k geographically compact groups of near-equal size.

    With ``sizes`` (one capacity per group, summing to at least the number of points),
    group i holds at most ``sizes[i]`` points, so a half day gets fewer stops.

    A capacitated k-means: centres start at spread-out points (farthest-point
    seeding, deterministic), then each round assigns points to the nearest centre
    that still has room, taking the points with the strongest preference first.
    Each day then gets a similar number of stops that are close to each other.
    Returns lists of indices into ``points``.
    """
    n = len(points)
    if sizes is not None:
        k = len(sizes)
        if sum(sizes) < n:
            raise ValueError("sizes must add up to at least the number of points")
    if not k or k <= 0:
        raise ValueError("k must be positive")
    if n == 0:
        return [[] for _ in range(k)]
    if sizes is None:
        k = min(k, n)
        caps = [math.ceil(n / k)] * k
    else:
        caps = list(sizes)
    xy = _project(points)

    # Farthest-point seeding from the point nearest the overall centre.
    cx = sum(x for x, _ in xy) / n
    cy = sum(y for _, y in xy) / n
    first = min(range(n), key=lambda i: (xy[i][0] - cx) ** 2 + (xy[i][1] - cy) ** 2)
    centres = [xy[first]]
    while len(centres) < min(k, n):
        far = max(range(n), key=lambda i: min((xy[i][0] - c[0]) ** 2 + (xy[i][1] - c[1]) ** 2 for c in centres))
        centres.append(xy[far])
    while len(centres) < k:
        centres.append(centres[-1])  # more groups than points: the extra groups stay empty

    assignment = [-1] * n
    for _ in range(iterations):
        dist = [[math.dist(xy[i], c) for c in centres] for i in range(n)]
        # Points whose best and second-best centres differ most choose first.
        def regret(i: int) -> float:
            d = sorted(dist[i])
            return (d[1] - d[0]) if len(d) > 1 else 0.0

        order = sorted(range(n), key=lambda i: (-regret(i), i))
        load = [0] * k
        new = [-1] * n
        for i in order:
            for c in sorted(range(k), key=lambda c: dist[i][c]):
                if load[c] < caps[c]:
                    new[i] = c
                    load[c] += 1
                    break
        if new == assignment:
            break
        assignment = new
        for c in range(k):
            members = [xy[i] for i in range(n) if assignment[i] == c]
            if members:
                centres[c] = (sum(x for x, _ in members) / len(members), sum(y for _, y in members) / len(members))
    groups = [[i for i in range(n) if assignment[i] == c] for c in range(k)]
    return groups if sizes is not None else [g for g in groups if g]


def path_length(order: Sequence[int], dist: Sequence[Sequence[float]], start: int | None = None,
                round_trip: bool = False) -> float:
    seq = ([start] if start is not None else []) + list(order) + ([start] if round_trip and start is not None else [])
    return sum(dist[a][b] for a, b in zip(seq, seq[1:]))


def order_stops(dist: Sequence[Sequence[float]], start: int | None = None, round_trip: bool = False) -> list[int]:
    """Order stops to keep total travel short: nearest neighbour, then 2-opt.

    ``dist`` is a square matrix over all nodes. If ``start`` is given (the hotel)
    the route begins there and, with ``round_trip``, returns there; ``start`` is
    not included in the returned order.
    """
    nodes = [i for i in range(len(dist)) if i != start]
    if len(nodes) <= 1:
        return nodes
    current = start if start is not None else nodes[0]
    remaining = set(nodes) - ({current} if start is None else set())
    order = [] if start is not None else [current]
    while remaining:
        nxt = min(remaining, key=lambda j: (dist[current][j], j))
        order.append(nxt)
        remaining.remove(nxt)
        current = nxt

    improved = True
    while improved:
        improved = False
        for i in range(len(order) - 1):
            for j in range(i + 1, len(order)):
                candidate = order[:i] + order[i:j + 1][::-1] + order[j + 1:]
                if path_length(candidate, dist, start, round_trip) + 1e-9 < path_length(order, dist, start, round_trip):
                    order = candidate
                    improved = True
    return order


def distance_matrix(points: Sequence[Point]) -> list[list[float]]:
    return [[haversine_km(a, b) for b in points] for a in points]
