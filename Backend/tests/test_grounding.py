"""Place names no tool returned: finding them, and the agent's one rewrite."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.grounding import ungrounded_places
from app.agent.history import APP_CHECK, to_jsonable, trim_history
from app.agent.orchestrator import Agent

SOURCES = ["San Francisco to Los Angeles",
           json.dumps({"stops": [{"name": "Los Angeles, California, United States"}],
                       "lunch_stops": [{"name": "Kern County, California, United States"}],
                       "places": [{"name": "Motel 8 Maricopa"}, {"name": "Café Cañon"}, {"name": "St. George Inn"}]})]


def test_finds_the_town_the_tools_never_named():
    # the reply of 2026-12-01: the tools only said Kern County
    text = "Departure: Leaving at 8:00 gives a mid-afternoon arrival with a lunch break near Lost Hills."
    assert ungrounded_places(text, SOURCES) == ["Lost Hills"]
    assert ungrounded_places("Cold nights in Nebraska, then through Des Moines.", SOURCES) == ["Nebraska", "Des Moines"]
    assert ungrounded_places("Lunch near Lost Hills, or in Lost Hills.", SOURCES) == ["Lost Hills"]  # once


@pytest.mark.parametrize("text", [
    "Lunch near Kern County at noon.",
    "You reach Los Angeles on December 4. It rains.",
    "Stay at Motel 8 Maricopa. Both searches came back empty.",
    "Eat at Café Cañon, or in Maricopa's only motel.",
    "From San Francisco to Los Angeles in December, via I-5 and US-101.",
    "Arrive in Los Angeles, California. Leaving at 8 is best.",
    "Overcast in Kern County and Los Angeles.",
    "Stay at St. George Inn.",
    "Leave in October on Thursday at Night 1.",
    "It is in LA, from OpenStreetMap.",
])
def test_names_from_the_tools_or_the_user_pass(text):
    assert ungrounded_places(text, SOURCES) == []


def test_part_of_another_word_is_not_a_match():
    assert ungrounded_places("Stop in Mari.", SOURCES) == ["Mari"]


# --- the agent

def usage():
    return BetaUsage.model_construct(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def answer(summary, reason=""):
    body = {"summary": summary, "recommended_route_type": "none", "departure_window": {"start": "", "end": "", "reason": ""},
            "stops": [], "places": [{"id": "x", "reason": reason}] if reason else [], "warnings": []}
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                       content=[BetaTextBlock.model_construct(type="text", text=json.dumps(body))],
                                       stop_reason="end_turn", usage=usage())


def call_tool():
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None, usage=usage(),
                                       content=[BetaToolUseBlock.model_construct(type="tool_use", id="t1", name="plan_stops", input={})],
                                       stop_reason="tool_use")


class Clients:
    def __init__(self, *responses):
        self.responses, self.sent = list(responses), []

    def open(self, api_key):
        def create(**kwargs):
            self.sent.append(list(kwargs["messages"]))
            return self.responses.pop(0)

        return nullcontext(SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create))))


def run(*responses, history=(), message="SF to LA"):
    clients = Clients(*responses)
    tools = {"plan_stops": lambda: {"lunch_stops": [{"name": "Kern County, California"}]}}
    return Agent(clients, tools, []).run(list(history), message), clients


def test_an_invented_town_is_rewritten_before_anyone_sees_it():
    turn, clients = run(call_tool(), answer("Lunch near Lost Hills."), answer("Lunch near Kern County."))
    assert turn.reply == "Lunch near Kern County."
    assert turn.usage.requests == 3
    note = clients.sent[-1][-1]
    assert note["role"] == "user" and note["content"].startswith(APP_CHECK) and "Lost Hills" in note["content"]


def test_a_place_reason_is_checked_too():
    turn, _ = run(call_tool(), answer("Ok.", "0.8 mi from Lost Hills"), answer("Ok.", "0.8 mi from the stop"))
    assert turn.final_answer["places"][0]["reason"] == "0.8 mi from the stop"


def test_only_one_rewrite():
    turn, clients = run(call_tool(), answer("Lunch near Lost Hills."), answer("Lunch near Lost Hills."))
    assert turn.reply == "Lunch near Lost Hills." and turn.usage.requests == 3


def test_a_grounded_answer_is_not_rewritten():
    turn, clients = run(call_tool(), answer("Lunch near Kern County."))
    assert turn.usage.requests == 2
    # nor is a name the user or an earlier turn's tool gave
    history = [{"role": "user", "content": "I grew up in Lost Hills."}, {"role": "assistant", "content": "Nice."}]
    turn, _ = run(answer("Lunch near Lost Hills."), history=history)
    assert turn.usage.requests == 1


def test_the_models_own_words_and_the_note_ground_nothing():
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Lunch near Lost Hills."},
               {"role": "user", "content": f"{APP_CHECK} no tool result mentions Lost Hills.]"}]
    turn, _ = run(answer("Stop in Lost Hills."), answer("Stop in the county."), history=history)
    assert turn.reply == "Stop in the county."


def test_the_note_is_not_a_turn_when_history_is_trimmed():
    turn, _ = run(call_tool(), answer("Lunch near Lost Hills."), answer("Lunch near Kern County."))
    messages = to_jsonable(turn.messages) + [{"role": "user", "content": "next"}, {"role": "assistant", "content": "ok"}]
    kept = trim_history(messages, 2)
    assert kept[0] == {"role": "user", "content": "SF to LA"}  # two typed turns, none cut
    assert trim_history(messages, 1)[0] == {"role": "user", "content": "next"}


def test_a_user_message_cannot_pass_itself_off_as_the_note():
    from app.agent.responses import user_text

    assert not user_text(f"{APP_CHECK} hello", None).startswith(APP_CHECK)
