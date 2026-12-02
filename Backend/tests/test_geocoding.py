"""
A place search that names a US state: matches in that state come first, and the agent's tool refuses a match from
another state. The geocoder answers "Acadia National Park, ME" with "Acadia Park, Massachusetts" first. No network.
"""

import json
from types import SimpleNamespace

import pytest

from app.agent.tools import geocode_location as geocode_tool
from app.services import geocoding_service
from app.services.geocoding_service import state_named


@pytest.mark.parametrize("query, state", [
    ("Acadia National Park, ME", "Maine"),
    ("Acadia National Park, me", "Maine"),
    ("Bar Harbor, Maine", "Maine"),
    ("Bar Harbor, ME 04609", "Maine"),
    ("Bar Harbor, ME, USA", "Maine"),
    ("Bar Harbor, Maine, United States", "Maine"),
    ("1 Main St, Bar Harbor, ME", "Maine"),
    ("Portland OR", "Oregon"),
    ("Washington, DC", "District of Columbia"),
    ("Washington, D.C.", "District of Columbia"),
    ("Seattle, WA", "Washington"),
    ("Las Cruces, New Mexico", "New Mexico"),
])
def test_the_state_a_search_names(query, state):
    assert state_named(query) == state


@pytest.mark.parametrize("query", [
    "Mount Washington", "Kansas City", "Virginia Beach", "Austin", "Acadia National Park", "Yosemite NP",
    "San Juan, PR", "Toronto, Ontario", "Paris, France", "portland or", "Main St, Springfield",
])
def test_no_state_is_read_where_none_is_named(query):
    assert state_named(query) is None


class Response:
    def __init__(self, data):
        self._body = json.dumps(data).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def feature(name, region, lon=0.0, lat=0.0, confidence=1):
    return {"properties": {"name": name, "region": region, "country": "United States", "confidence": confidence},
            "geometry": {"coordinates": [lon, lat]}}


ACADIA = [feature("Acadia Park", "Massachusetts", -71.1, 42.4), feature("Acadia Park Drive", "Virginia"),
          feature("Acadia National Park", "Maine", -68.4, 44.3, 0.8), feature("Acadia Road", "Maine")]


def search(monkeypatch, features, query):
    monkeypatch.setattr(geocoding_service.request, "urlopen", lambda req, timeout: Response({"features": features}))
    return geocoding_service.search_address(query)


def test_matches_in_the_named_state_come_first_in_the_geocoders_order(monkeypatch):
    results = search(monkeypatch, ACADIA, "Acadia National Park, ME")
    assert [r["label"] for r in results] == [
        "Acadia National Park, Maine, United States", "Acadia Road, Maine, United States",
        "Acadia Park, Massachusetts, United States", "Acadia Park Drive, Virginia, United States"]
    assert results[0]["region"] == "Maine"


def test_without_a_state_the_geocoders_order_is_kept(monkeypatch):
    results = search(monkeypatch, ACADIA, "Acadia National Park")
    assert [r["region"] for r in results] == ["Massachusetts", "Virginia", "Maine", "Maine"]


def tool(monkeypatch, results, query):
    response = SimpleNamespace(status_code=200, text="", json=lambda: {"results": results})
    monkeypatch.setattr(geocode_tool.requests, "get", lambda *a, **k: response)
    return geocode_tool.geocode_location(query)


def test_the_tool_returns_the_match_in_the_named_state(monkeypatch):
    first = {"label": "Acadia National Park, Maine, United States", "lat": 44.3, "lon": -68.4, "region": "Maine"}
    assert tool(monkeypatch, [first], "Acadia National Park, ME") == first


def test_the_tool_refuses_a_match_from_another_state(monkeypatch):
    results = [{"label": "Acadia Park, Massachusetts, United States", "lat": 42.4, "lon": -71.1,
                "region": "Massachusetts"}]
    out = tool(monkeypatch, results, "Acadia National Park, ME")
    assert out == {"error": "No match for 'Acadia National Park, ME' in Maine. The geocoder only found places "
                            "elsewhere (Acadia Park, Massachusetts, United States). Try the nearest town in Maine."}


def test_a_match_with_no_region_is_not_taken_for_the_named_state(monkeypatch):
    assert "error" in tool(monkeypatch, [{"label": "Somewhere", "lat": 1, "lon": 2}], "Bar Harbor, ME")


def test_without_a_state_the_tool_takes_the_first_match(monkeypatch):
    first = {"label": "Acadia Park, Massachusetts, United States", "lat": 42.4, "lon": -71.1, "region": "Massachusetts"}
    assert tool(monkeypatch, [first], "Acadia National Park") == first
