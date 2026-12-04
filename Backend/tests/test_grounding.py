"""Place names and clock times no tool returned, and wrong weekdays: finding them, and the agent's one rewrite."""

import inspect
import json
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.agent.grounding import ungrounded_places, ungrounded_times, wrong_weekdays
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


def test_a_web_address_grounds_no_place():
    # the Boston reply of 2026-12-02: "Belfast" was only in a McDonald's link
    sources = [json.dumps({"places": [{"name": "McDonald's", "website": "https://www.mcdonalds.com/us/en-us/location/me/belfast/282-main-st/2501.html"}]})]
    assert ungrounded_places("Lodging is 9.5 miles away in the Belfast area.", sources) == ["Belfast"]
    assert ungrounded_places("Eat in Belfast.", [*sources, "Belfast, Maine"]) == []
    assert ungrounded_places("Stay near Saco.", ["see www.saco-motels.com or Saco"]) == []


def test_part_of_another_word_is_not_a_match():
    assert ungrounded_places("Stop in Mari.", SOURCES) == ["Mari"]


# --- clock times

TIMES = ["Seattle to Portland. Can we have dinner at 7:30 pm?",
         json.dumps({"start": "2026-12-02T08:00-08:00", "stops": [{"arrival_time": "2026-12-02T14:46-08:00"}],
                     "places": [{"facts": ["hours: Mo-Su 11:00-21:00"]}], "notes": ["driving reaches noon"]})]
NINE = "Departure: Leaving by 9:00 still gets you to Portland before dark, with a lunch stop around noon."


def test_finds_the_time_the_tools_never_gave():
    # the reply of 2026-12-01, full run 1: the plan started at 8:00
    assert ungrounded_times(NINE, TIMES) == ["9:00"]
    assert ungrounded_times("Leave at 9:00, yes, 9:00, or 6 a.m.", TIMES) == ["9:00", "6 a.m"]
    assert ungrounded_times("Arrive at 2:45 pm.", TIMES) == ["2:45 pm"]  # to the minute


@pytest.mark.parametrize("text", [
    "An 8:00 start arrives at 14:46.",
    "Leave at 8 am, arrive at 2:46 p.m.",
    "Leave at 8 am; open 11 am to 9 pm.",
    "Open 11:00-21:00.",
    "Dinner at 19:30, or 7:30pm.",
    "Lunch at 12:00, or 12 pm.",
    "A 6.8 hour drive of 188.1 miles, 45% rain, I-5 and US-101, 2 x 1.75, 47°F on Dec 2.",
    "2026-12-02T08:00-08:00",
])
def test_times_from_the_tools_or_the_user_pass(text):
    assert ungrounded_times(text, TIMES) == []


def test_a_utc_offset_is_not_a_time_of_day():
    assert ungrounded_times("Leave at 5:00.", ["2026-12-02T08:00-05:00", "2026-12-02T08:00:00+05:00"]) == ["5:00"]


# --- weekdays

TODAY = date(2026, 12, 2)
DATES = [json.dumps({"start": "2026-12-04T08:00-06:00", "stops": [{"arrival_date": "2027-01-01"}]})]


def test_finds_the_weekday_of_another_day():
    # the reply of 2026-12-01, full run 2
    assert wrong_weekdays("Leave Thursday, December 4 at 8:00 on the fastest route.", DATES, TODAY) == [
        "Thursday, December 4 is a Friday"]


@pytest.mark.parametrize("text", [
    "Thursday December 4", "Thu Dec 4", "Thurs, Dec. 4th", "Thursday 4 December", "Thursday the 4th of December",
    "Thursday 12/4", "Thursday (2026-12-04)", "Thursday, December 4, 2026", "December 4 (Thursday)", "Dec 4, a Thursday",
    "Friday, January 2", "Monday, Jan 1", "Sunday, March 1",  # 1 March 2026 is a Sunday, but 2027's is nearer
])
def test_wrong_weekdays_in_other_forms(text):
    assert len(wrong_weekdays(text, DATES, TODAY)) == 1


@pytest.mark.parametrize("text", [
    "Friday, December 4", "Fri Dec 4", "Friday 4 December", "Fri 12/4", "2026-12-04 (Friday)", "Friday, January 1",
    "Open Monday to Thursday, 4 miles away.", "Opens at 11:00 on Thursday. December 4 looks dry.",
    "Thursday, then December 4", "Friday, December 4, 2026", "Monday, March 1", "Tuesday, February 30",
    "Saturday, and May 4 is later", "Sunrise 12/4",
])
def test_right_weekdays_and_weekdays_alone_pass(text):
    assert wrong_weekdays(text, DATES, TODAY) == []


def test_the_model_is_given_the_weekday_of_each_date():
    from app.agent.model_view import model_view

    seen = model_view({"start": "2026-12-04T08:00-06:00", "stops": [{"arrival_date": "2026-12-05", "forecast": {"date": "2026-12-05"}}]})
    assert seen["start_weekday"] == "Friday"
    assert seen["stops"][0]["arrival_date_weekday"] == seen["stops"][0]["forecast"]["date_weekday"] == "Saturday"
    assert model_view({"duration_seconds": 21498})["duration_hm"] == "5 h 58 min"
    assert model_view({"duration_seconds": 1500})["duration_hm"] == "25 min"
    assert model_view({"start": [1.0, 2.0], "date": None, "arrival_date": "soon"}) == {
        "start": [1.0, 2.0], "date": None, "arrival_date": "soon"}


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


def test_an_invented_time_is_rewritten_before_anyone_sees_it():
    turn, clients = run(call_tool(), answer("Leaving by 9:00 gets you there before dark."), answer("Leave in the morning."))
    assert turn.reply == "Leave in the morning."
    note = clients.sent[-1][-1]["content"]
    assert note.startswith(APP_CHECK) and "9:00" in note and "time" in note and "county" not in note


def test_a_place_and_a_time_share_the_one_rewrite():
    turn, clients = run(call_tool(), answer("Lunch near Lost Hills at 9:00."), answer("Lunch near Lost Hills."))
    note = clients.sent[-1][-1]["content"]
    assert "Lost Hills, 9:00" in note and "county" in note
    assert turn.reply == "Lunch near Lost Hills." and turn.usage.requests == 3
    # the send-back is recorded with what was found and the draft the user never saw
    [back] = turn.sent_back
    assert (back["reason"], back["after_steps"]) == ("unbacked", 1)
    assert back["found"] == {"places": ["Lost Hills"], "times": ["9:00"], "weekdays": [], "ids": [], "nearest": []}
    assert back["draft"]["summary"] == "Lunch near Lost Hills at 9:00."


def test_a_time_the_user_gave_is_not_rewritten():
    turn, _ = run(answer("Leaving at 9:00 works."), message="SF to LA, leaving 9am")
    assert turn.usage.requests == 1


def test_a_wrong_weekday_is_rewritten_before_anyone_sees_it():
    turn, clients = run(answer("Leave Thursday, December 4, 2026."), answer("Leave Friday, December 4, 2026."), message="SF to LA")
    assert turn.reply == "Leave Friday, December 4, 2026."
    note = clients.sent[-1][-1]["content"]
    assert note.startswith(APP_CHECK) and "Thursday, December 4, 2026 is a Friday" in note and "mentions" not in note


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


# --- a place called nearest that isn't ---------------------------------------------------------------------

SWEETWATER = {"id": "osm:way/1", "name": "Sweetwater Laguna Mountain Campground (Free, BLM)", "kind": "stay",
              "category": "camp_site", "distance_mi": 3.4}
LAGUNA = {"id": "osm:way/2", "name": "Laguna Mountain Campground", "kind": "stay", "category": "camp_site",
          "distance_mi": 4.5}
PLACES = {"groups": [{"near": "8-1", "kind": "stay", "places": [SWEETWATER, LAGUNA]},
                     {"near": "8-1", "kind": "food", "places": []}]}


def find_places():
    return BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None, usage=usage(),
                                       content=[BetaToolUseBlock.model_construct(type="tool_use", id="f1", name="find_places",
                                                                                 input={})],
                                       stop_reason="tool_use")


def run_places(*responses, history=()):
    clients = Clients(*responses)
    return Agent(clients, {"find_places": lambda: PLACES}, []).run(list(history), "Where can we camp?"), clients


def test_a_wrong_nearest_is_rewritten_before_anyone_sees_it():
    # live, 2026-12-04, sf-la-nearest: "The nearest campground on the plan is still Laguna Mountain Campground"
    wrong = "The nearest campground on the plan is still Laguna Mountain Campground."
    right = "The nearest campground is Sweetwater Laguna Mountain Campground, 3.4 mi away."
    turn, clients = run_places(find_places(), answer(wrong), answer(right))
    assert turn.reply == right and turn.usage.requests == 3
    note = clients.sent[-1][-1]["content"]
    assert note.startswith(APP_CHECK)
    assert ("Not the nearest: Laguna Mountain Campground called nearest, but Sweetwater Laguna Mountain Campground "
            "(Free, BLM) is 3.4 mi away.") in note
    assert "name the closer one as the nearest, or drop the word" in note
    assert turn.sent_back[0]["found"]["nearest"] == [
        "Laguna Mountain Campground called nearest, but Sweetwater Laguna Mountain Campground (Free, BLM) is 3.4 mi away"]


def test_a_right_or_narrowed_nearest_is_not_rewritten():
    for reply in ("Sweetwater Laguna Mountain Campground is the nearest campground.",
                  "The nearest campground that allows RVs is Laguna Mountain Campground."):
        turn, _ = run_places(find_places(), answer(reply))
        assert turn.usage.requests == 2, reply


def test_a_nearest_in_a_place_reason_is_checked_by_id():
    body = {"summary": "Camp at Laguna.", "recommended_route_type": "none",
            "departure_window": {"start": "", "end": "", "reason": ""}, "stops": [],
            "places": [{"id": "osm:way/2", "reason": "4.5 mi away, the closest campground"}], "warnings": []}
    draft = BetaMessage.model_construct(id="m", type="message", role="assistant", model="t", stop_details=None,
                                        content=[BetaTextBlock.model_construct(type="text", text=json.dumps(body))],
                                        stop_reason="end_turn", usage=usage())
    turn, clients = run_places(find_places(), draft, answer("Camp at Laguna."))
    assert "place osm:way/2 called nearest, but Sweetwater" in clients.sent[-1][-1]["content"]


def test_places_found_in_an_earlier_turn_count():
    # the live failure was in a second turn, about places the first turn found
    first, _ = run_places(find_places(), answer("Two campgrounds found."))
    turn, clients = run_places(answer("The nearest campground is Laguna Mountain Campground."),
                               answer("The nearest campground is Sweetwater Laguna Mountain Campground."),
                               history=to_jsonable(first.messages))
    assert turn.usage.requests == 2 and "Not the nearest" in clients.sent[-1][-1]["content"]


def test_the_prompt_says_temperatures_are_fahrenheit():
    # live, 2026-12-04: replies said "a high of 51.8" with no unit. Every forecast the agent gets is in °F (the
    # weather service's default); the tool results stay as they were, since putting the unit in them made the
    # Las Vegas case fetch and repeat forecasts it had never asked for
    from app.agent.prompt import SYSTEM_PROMPT
    from app.services import nws, weather_service

    assert "Temperatures in tool results are in °F: write each one with °F" in SYSTEM_PROMPT
    for fetch in (weather_service.get_forecast, weather_service.get_forecast_for_date, nws.daily_forecast):
        assert inspect.signature(fetch).parameters["units"].default == "fahrenheit"


def test_the_apps_own_notes_ground_nothing():
    from app.agent.orchestrator import _given, answer_now_note

    messages = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "{}"},
                                             {"type": "text", "text": answer_now_note("idle")}]}]
    assert _given(messages) == ["{}"]
