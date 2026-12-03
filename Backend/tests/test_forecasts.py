"""
get_weather_forecast runs only after plan_stops has given arrival dates, and must name one; and a call that only
restates a tool's default is the same call (the per-turn cache serves it, check f counts it as a repeat).
"""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.call_args import without_defaults
from app.agent.forecasts import planned_stops, refuse_weather_before_plan
from app.agent.history import APP_CHECK
from app.agent.orchestrator import Agent, get_agent
from app.agent.tools.generate_route import generate_routes
from app.agent.tools.get_weather import TOOL_SCHEMA as WEATHER_SCHEMA
from evals.checks import Session, TurnRecord, no_duplicate_work


def usage():
    return BetaUsage.model_construct(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def call(*calls):
    """One assistant message calling each (tool, args) in calls."""
    blocks = [BetaToolUseBlock.model_construct(type="tool_use", id=f"t{i}-{name}", name=name, input=args)
              for i, (name, args) in enumerate(calls)]
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                       usage=usage(), content=blocks, stop_reason="tool_use")


def answer(summary="Done."):
    body = {"summary": summary, "recommended_route_type": "none", "departure_window": {"start": "", "end": "", "reason": ""},
            "stops": [], "places": [], "warnings": []}
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None, usage=usage(),
                                       content=[BetaTextBlock.model_construct(type="text", text=json.dumps(body))],
                                       stop_reason="end_turn")


def run(tools, *responses, history=()):
    responses = list(responses)
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **k: responses.pop(0))))
    agent = Agent(SimpleNamespace(open=lambda key: nullcontext(client)), tools, [],
                  guards={"get_weather_forecast": refuse_weather_before_plan})
    return agent.run(list(history), "NYC to DC, compare the routes")


WEATHER = ("get_weather_forecast", {"lat": 38.8, "lon": -77.0, "target_date": "2026-12-03"})


def tools(fetched):
    return {"plan_stops": lambda trip_id, route_id: {"stops": [{"arrival_date": "2026-12-03"}]},
            "get_weather_forecast": lambda **a: fetched.append(a) or {"date": a["target_date"]}}


def test_weather_before_any_plan_is_refused_without_calling_the_backend():
    # live, 2026-12-02: asked only to compare routes, the agent fetched an undated forecast it never used
    fetched = []
    turn = run(tools(fetched), call(WEATHER), answer())
    assert fetched == []
    assert turn.steps[0].error.startswith("not run: weather is judged on arrival dates")


def test_weather_after_plan_stops_runs():
    fetched = []
    turn = run(tools(fetched), call(("plan_stops", {"trip_id": 6, "route_id": 11})), call(WEATHER), answer())
    assert len(fetched) == 1 and turn.steps[1].error is None


def test_a_plan_from_an_earlier_turn_counts_and_a_failed_one_does_not():
    use = {"type": "tool_use", "id": "p1", "name": "plan_stops", "input": {}}
    ok = [{"role": "assistant", "content": [use]},
          {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "p1", "content": "{}"}]}]
    failed = [ok[0], {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "p1", "content": "x", "is_error": True}]}]
    assert planned_stops(ok) and refuse_weather_before_plan(ok) is None
    assert not planned_stops(failed) and refuse_weather_before_plan(failed)
    # a result for some other tool's call doesn't count
    other = [{"role": "assistant", "content": [{**use, "name": "generate_routes"}]}, ok[1]]
    assert not planned_stops(other)


def test_a_forecast_must_name_its_date():
    assert "target_date" in WEATHER_SCHEMA["input_schema"]["required"]


def test_the_apps_agent_has_the_weather_guard():
    assert get_agent().guards["get_weather_forecast"] is refuse_weather_before_plan


# --- a call that restates a default ------------------------------------------------------------------------

def test_an_argument_equal_to_its_default_is_left_out():
    assert without_defaults(generate_routes, {"trip_id": 6, "force": False}) == {"trip_id": 6}
    assert without_defaults(generate_routes, {"trip_id": 6, "force": True}) == {"trip_id": 6, "force": True}
    assert without_defaults(generate_routes, {"trip_id": 6, "force": 0}) == {"trip_id": 6, "force": 0}  # not False
    assert without_defaults(None, {"force": False}) == {"force": False}


def test_generate_routes_with_force_false_is_served_from_the_cache():
    # live, 2026-12-02: nyc-dc-compare asked for the routes again with force: false
    ran = []
    routes = {"generate_routes": lambda trip_id, force=False: ran.append(force) or {"routes": []}}
    turn = run(routes, call(("generate_routes", {"trip_id": 6})), call(("generate_routes", {"trip_id": 6, "force": False})),
               answer())
    assert ran == [False] and [s.cached for s in turn.steps] == [False, True]


def test_a_repeated_call_is_told_it_has_the_result_already():
    # live, 2026-12-03: boston-acadia-3-days asked for one forecast seven more times, each served from the cache
    fetched = []
    plan = ("plan_stops", {"trip_id": 6, "route_id": 11})
    turn = run(tools(fetched), call(plan), call(WEATHER), call(WEATHER), answer())
    assert len(fetched) == 1 and [s.cached for s in turn.steps] == [False, False, True]
    results = [m["content"][0]["content"] for m in turn.messages
               if m["role"] == "user" and isinstance(m["content"], list)]
    assert "2026-12-03" in results[1]
    assert results[2].startswith(APP_CHECK) and "already made this exact get_weather_forecast call" in results[2]
    assert turn.steps[2].full_result == {"date": "2026-12-03"}  # the step still records the result


def test_check_f_counts_force_false_as_a_repeat():
    def step(args):
        return SimpleNamespace(tool="generate_routes", args=args, full_result={"routes": []}, error=None, cached=False)

    repeat = Session("t", [TurnRecord("p", "x", None, [step({"trip_id": 6}), step({"trip_id": 6, "force": False})])])
    forced = Session("t", [TurnRecord("p", "x", None, [step({"trip_id": 6}), step({"trip_id": 6, "force": True})])])
    assert not no_duplicate_work(repeat).passed
    assert no_duplicate_work(forced).passed
