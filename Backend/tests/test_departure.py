"""A question about when to leave is answered on more than one start day."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.departure import asks_when_to_leave, start_days
from app.agent.history import APP_CHECK
from app.agent.orchestrator import Agent
from evals.checks import Session, TurnRecord, compares_departure_days


@pytest.mark.parametrize("text", [
    "When is the best time this week to leave Austin for San Francisco, given the weather where I'll be each day?",
    "When should we leave?", "Which day is best to go?", "What's the best day to head out, Friday or Saturday?",
    "Best time to leave SF for LA this week?", "When's a good time to set off for Denver?",
    "Should I leave on Friday or Saturday, which day is better?", "Austin to Denver: what day should I leave?",
    "[App context: trip_id 3]\nWhen should we depart?",
])
def test_asking_when_to_leave(text):
    assert asks_when_to_leave(text)


@pytest.mark.parametrize("text", [
    "When we leave tomorrow at 8, where should we stop?", "SF to LA, leave tomorrow at 8am",
    "When I get to Vegas, where can I eat?", "Plan a scenic trip from Seattle to Portland.",
    "What time do we arrive?", "Which route is best?", "Where should I stop overnight?", "When does it open?",
])
def test_other_messages(text):
    assert not asks_when_to_leave(text)


def plan(start, error=None):
    return SimpleNamespace(tool="plan_stops", error=error, full_result=None if error else {"start": start, "stops": []})


def test_start_days_counts_days_not_calls():
    steps = [plan("2026-12-03T08:00-06:00"), plan("2026-12-03T10:00-06:00"), plan("2026-12-04T08:00-06:00"),
             plan(None, error="boom")]
    assert start_days(steps) == ["2026-12-03", "2026-12-04"]


def test_the_check_wants_the_cases_number_of_days():
    one = TurnRecord("When should I leave?", "Thursday.", None, [plan("2026-12-03T08:00-06:00")])
    three = TurnRecord("When should I leave?", "Friday.", None, [plan(f"2026-12-0{d}T08:00-06:00") for d in (3, 4, 5)])
    assert not compares_departure_days(Session("t", [one], {"min_start_days": 3})).passed
    assert compares_departure_days(Session("t", [three], {"min_start_days": 3})).passed
    assert compares_departure_days(Session("t", [one])).passed  # a case that doesn't ask


# --- the agent

def usage():
    return BetaUsage.model_construct(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def plan_call(start):
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None, usage=usage(),
                                       content=[BetaToolUseBlock.model_construct(type="tool_use", id=f"t{start}", name="plan_stops",
                                                                                 input={"start": start})], stop_reason="tool_use")


def answer(summary):
    body = {"summary": summary, "recommended_route_type": "none", "departure_window": {"start": "", "end": "", "reason": ""},
            "stops": [], "places": [], "warnings": []}
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None, usage=usage(),
                                       content=[BetaTextBlock.model_construct(type="text", text=json.dumps(body))], stop_reason="end_turn")


def run(message, *responses):
    responses, sent = list(responses), []

    def create(**kwargs):
        sent.append(list(kwargs["messages"]))
        return responses.pop(0)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    tools = {"plan_stops": lambda start: {"start": start, "stops": []}}
    return Agent(SimpleNamespace(open=lambda key: nullcontext(client)), tools, []).run([], message), sent


def test_one_start_day_is_sent_back_once_to_plan_more():
    turn, sent = run("When should we leave?", plan_call("2026-12-03T08:00"), answer("Leave Thursday."),
                     plan_call("2026-12-04T08:00"), plan_call("2026-12-05T08:00"), answer("Leave Friday."))
    note = sent[2][-1]["content"]
    assert note.startswith(APP_CHECK) and "one start day (2026-12-03)" in note
    assert turn.reply == "Leave Friday." and len(turn.steps) == 3
    # recorded, so a report can show what the agent did after being sent back
    [back] = turn.sent_back
    assert (back["reason"], back["after_steps"], back["start_days"]) == ("compare_days", 1, ["2026-12-03"])
    assert back["draft"]["summary"] == "Leave Thursday."


def test_only_once():
    turn, _ = run("When should we leave?", plan_call("2026-12-03T08:00"), answer("Leave Thursday."), answer("Thursday."))
    assert turn.reply == "Thursday." and turn.usage.requests == 3


def test_two_days_or_another_question_is_not_sent_back():
    turn, _ = run("When should we leave, Friday or Saturday?", plan_call("2026-12-04T08:00"), plan_call("2026-12-05T08:00"),
                  answer("Friday."))
    assert turn.usage.requests == 3
    turn, _ = run("SF to LA tomorrow at 8", plan_call("2026-12-03T08:00"), answer("Ok."))
    assert turn.usage.requests == 2 and turn.sent_back == []
