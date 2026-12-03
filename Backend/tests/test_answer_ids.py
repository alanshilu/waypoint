"""The stop and place ids in a final answer are ones the tools returned, or are put right before the user sees them."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.answer_ids import correct_ids, known_ids
from app.agent.history import APP_CHECK
from app.agent.model_view import model_view
from app.agent.orchestrator import Agent

PLACES = {"groups": [{"near": "1-2", "kind": "food", "places": [
    {"id": "osm:way/1271302087", "name": "Chipotle", "distance_mi": 1.6},
    {"id": "osm:node/12663664820", "name": "Freddy's", "distance_mi": 1.7}]}]}
STOPS = {"stops": [{"id": "1-1", "name": "Hudspeth County"}, {"id": "1-2", "name": "Goodyear"}],
         "lunch_stops": [{"id": "1-1-lunch", "name": "Crockett County"}]}


def results(*tool_results, is_error=False):
    return [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": f"t{i}", "content": json.dumps(model_view(r)), **({"is_error": True} if is_error else {})}
        for i, r in enumerate(tool_results)]}]


def final(places=(), stops=()):
    return {"summary": "Ok.", "recommended_route_type": "fastest", "departure_window": {"start": "", "end": "", "reason": ""},
            "stops": list(stops), "places": [{"id": p, "reason": "close"} for p in places], "warnings": []}


def test_ids_come_from_find_places_and_plan_stops():
    known = known_ids(results(PLACES, STOPS))
    assert known.places == {"osm:way/1271302087", "osm:node/12663664820"}
    assert known.stops == {"1-1", "1-2", "1-1-lunch"}
    assert known_ids(results(PLACES, is_error=True)).places == set()


def test_the_right_number_with_the_wrong_type_is_corrected():
    # live, 2026-12-03: "osm:node/1271302087" for a place find_places returned as "osm:way/1271302087"
    answer, fixed, unknown = correct_ids(final(["osm:node/1271302087", "osm:node/12663664820"], ["1-1", "1-2"]),
                                         results(PLACES, STOPS))
    assert [p["id"] for p in answer["places"]] == ["osm:way/1271302087", "osm:node/12663664820"]
    assert fixed == [{"from": "osm:node/1271302087", "to": "osm:way/1271302087"}] and unknown == []


def test_an_id_no_tool_gave_is_unknown_and_the_answer_is_not_changed():
    given = final(["osm:node/999"], ["1-9"])
    answer, fixed, unknown = correct_ids(given, results(PLACES, STOPS))
    assert answer == given and fixed == [] and unknown == ["osm:node/999", "1-9"]


def test_nothing_is_checked_without_results_to_check_against():
    # a trimmed history: no find_places or plan_stops result left to compare with
    assert correct_ids(final(["osm:node/1"], ["1-1"]), results())[1:] == ([], [])


def test_a_send_back_note_grounds_no_id():
    note = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x",
                                          "content": f"{APP_CHECK} osm:node/1 ...]"}]}]
    assert known_ids(note).places == set()


def usage():
    return BetaUsage.model_construct(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def run(*answers):
    responses = [BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                             usage=usage(), stop_reason="tool_use",
                                             content=[BetaToolUseBlock.model_construct(type="tool_use", id="f", name="find_places",
                                                                                       input={"points": []})])]
    responses += [BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                              usage=usage(), stop_reason="end_turn",
                                              content=[BetaTextBlock.model_construct(type="text", text=json.dumps(a))])
                  for a in answers]
    sent = []

    def create(**kwargs):
        sent.append(list(kwargs["messages"]))
        return responses.pop(0)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    agent = Agent(SimpleNamespace(open=lambda key: nullcontext(client)), {"find_places": lambda points: PLACES}, [])
    return agent.run([], "Austin to SF, where to eat?"), sent


def test_the_agent_shows_the_corrected_id_without_a_send_back():
    turn, _ = run(final(["osm:node/1271302087"]))
    assert turn.final_answer["places"][0]["id"] == "osm:way/1271302087"
    assert turn.id_fixes == [{"from": "osm:node/1271302087", "to": "osm:way/1271302087"}]
    assert turn.sent_back == [] and turn.usage.requests == 2


def test_an_unknown_id_is_sent_back_once():
    turn, sent = run(final(["osm:node/999"]), final(["osm:node/12663664820"]))
    note = sent[-1][-1]["content"]
    assert note.startswith(APP_CHECK) and "osm:node/999" in note and "Copy each stop and place id exactly" in note
    assert turn.final_answer["places"][0]["id"] == "osm:node/12663664820"
    assert [b["found"]["ids"] for b in turn.sent_back] == [["osm:node/999"]]
