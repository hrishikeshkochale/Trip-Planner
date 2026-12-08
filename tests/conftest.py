import os

import pytest

from trip_planner.planner import Services, TripRequest, build_plan


@pytest.fixture(autouse=True)
def no_keys(monkeypatch, tmp_path):
    """Tests never touch the network, real keys or the user's cache."""
    for var in ("SERPAPI_API_KEY", "SERPAPI_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TRIP_PLANNER_CACHE", str(tmp_path / "cache"))


def demo_request(**overrides) -> TripRequest:
    base = dict(origin="New York", destination="Paris", start="2026-12-14", end="2026-12-19", adults=2,
                budget=5200, interests=["museums", "landmarks", "history"])
    base.update(overrides)
    return TripRequest(**base)


@pytest.fixture
def demo():
    return Services.demo()


@pytest.fixture
def demo_plan():
    return build_plan(demo_request(), Services.demo())
