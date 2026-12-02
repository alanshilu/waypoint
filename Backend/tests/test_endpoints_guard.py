"""create_trip saves a trip only between places the conversation gave: geocoded, or the trip in the app context."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.endpoints import known_points, refuse_unknown_endpoints
from app.agent.history import APP_CHECK
from app.agent.model_view import model_view
from app.agent.orchestrator import Agent, get_agent

NYC = {"label": "New York, New York, United States", "lon": -73.9708, "lat": 40.68295, "confidence": 1, "region": "New York"}
DC = {"label": "Washington, District of Columbia, United States", "lon": -77.01712, "lat": 38.82652, "confidence": 1}
TRIP = {"name": "New York City to Washington, DC", "origin_label": NYC["label"], "origin_lat": 40.68295,
        "origin_lon": -73.9708, "destination_label": DC["label"], "destination_lat": 38.82652, "destination_lon": -77.01712}
JUNK = {"name": "x", "origin_label": "x", "origin_lat": 0, "origin_lon": 0, "destination_label": "x",
        "destination_lat": 0, "destination_lon": 0}


def geocoded(*places):
    return [{"role": "user", "content": "NYC to DC"}, {"role": "assistant", "content": []},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"g{i}", "content": json.dumps(model_view(p))}
                                         for i, p in enumerate(places)]}]


def test_geocoded_ends_are_saved():
    assert refuse_unknown_endpoints(geocoded(NYC, DC), TRIP) is None
    # copied coordinates, rounded a little
    assert refuse_unknown_endpoints(geocoded(NYC, DC), {**TRIP, "origin_lat": 40.683, "origin_lon": -73.971}) is None


def test_a_trip_from_nowhere_is_refused():
    # live, 2026-12-03: a trip named "x" from 0,0 to 0,0, created after the answer was complete
    reason = refuse_unknown_endpoints(geocoded(NYC, DC), JUNK)
    assert reason.startswith("not run: the origin and destination coordinates") and "nothing was saved" in reason
    one = refuse_unknown_endpoints(geocoded(NYC), TRIP)
    assert "the destination coordinates" in one and "origin" not in one.split("coordinates")[0]


def test_the_trip_in_the_app_context_counts():
    context = [{"role": "user", "content": "[App context: the trip on screen is trip_id 3, from New York (40.68295, "
                                           "-73.97080) to Washington (38.82652, -77.01712)]\nplan it again"}]
    assert refuse_unknown_endpoints(context, TRIP) is None


def test_a_failed_result_and_a_send_back_note_ground_nothing():
    failed = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "g", "is_error": True,
                                            "content": json.dumps(NYC)}]}]
    assert known_points(failed) == []
    note = [{"role": "user", "content": f"{APP_CHECK} the trip from (40.68295, -73.9708) is wrong.]"}]
    assert known_points(note) == []


def usage():
    return BetaUsage.model_construct(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def test_the_agent_never_saves_a_junk_trip():
    saved = []
    calls = [("geocode_location", {"query": "NYC"}), ("geocode_location", {"query": "DC"}), ("create_trip", TRIP),
             ("create_trip", JUNK)]
    responses = [BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                             usage=usage(), stop_reason="tool_use",
                                             content=[BetaToolUseBlock.model_construct(type="tool_use", id=f"t{i}",
                                                                                       name=n, input=a)])
                 for i, (n, a) in enumerate(calls)]
    body = {"summary": "Done.", "recommended_route_type": "none", "departure_window": {"start": "", "end": "", "reason": ""},
            "stops": [], "places": [], "warnings": []}
    responses.append(BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                                 usage=usage(), stop_reason="end_turn",
                                                 content=[BetaTextBlock.model_construct(type="text", text=json.dumps(body))]))
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **k: responses.pop(0))))
    tools = {"geocode_location": lambda query: NYC if query == "NYC" else DC,
             "create_trip": lambda **a: saved.append(a["name"]) or {"trip_id": len(saved)}}
    turn = Agent(SimpleNamespace(open=lambda key: nullcontext(client)), tools, [],
                 guards={"create_trip": refuse_unknown_endpoints}).run([], "NYC to DC")
    assert saved == [TRIP["name"]]
    assert turn.steps[3].error.startswith("not run:")


def test_the_apps_agent_has_the_trip_guard():
    assert get_agent().guards["create_trip"] is refuse_unknown_endpoints
