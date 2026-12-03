"""
The ids in a final answer must be ones the tools returned: the app finds the stops and places to show by id, so an
id no tool gave shows nothing. Live, 2026-12-03: the agent recommended "osm:node/1271302087" for a place find_places
had returned as "osm:way/1271302087" (the number copied, the type not).

An id whose number matches exactly one returned id of another type is corrected before the user sees the answer.
Any other unknown id is sent back once with the other unbacked claims (orchestrator.py). Ids are checked only
against results still in the conversation; with none there (a trimmed history), nothing is checked.
"""

from __future__ import annotations

import copy
import json
from typing import NamedTuple

from app.agent.history import APP_CHECK


class Known(NamedTuple):
    places: set[str]
    stops: set[str]


def _collect(value, known: Known, key: str | None = None) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _collect(v, known, k)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and item.get("id") is not None:
                if key == "places":
                    known.places.add(str(item["id"]))
                elif key in ("stops", "lunch_stops"):
                    known.stops.add(str(item["id"]))
            _collect(item, known, key)


def known_ids(messages: list) -> Known:
    """The place ids (find_places) and stop ids (plan_stops) in the conversation's successful tool results."""
    known = Known(set(), set())
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result" or block.get("is_error"):
                continue
            text = block.get("content")
            if not isinstance(text, str) or text.startswith(APP_CHECK):
                continue
            try:
                _collect(json.loads(text), known)
            except ValueError:
                continue
    return known


def _number(place_id: str) -> str:
    """'osm:way/1271302087' -> '1271302087'; an id with no type is its own number."""
    return place_id.rsplit("/", 1)[-1]


def correct_ids(answer: dict, messages: list) -> tuple[dict, list[dict], list[str]]:
    """
    (answer with mistyped place ids corrected, the corrections as {"from", "to"}, the ids still unknown). Nothing
    is checked for a kind of id no result in the conversation gives.
    """
    known = known_ids(messages)
    answer = copy.deepcopy(answer)
    fixed: list[dict] = []
    unknown: list[str] = []
    if known.places:
        for place in answer.get("places") or []:
            if not isinstance(place, dict) or str(place.get("id")) in known.places:
                continue
            given = str(place.get("id"))
            same = [p for p in known.places if _number(p) == _number(given)]
            if len(same) == 1:
                place["id"] = same[0]
                fixed.append({"from": given, "to": same[0]})
            else:
                unknown.append(given)
    if known.stops:
        unknown += [str(s) for s in answer.get("stops") or [] if str(s) not in known.stops]
    return answer, fixed, list(dict.fromkeys(unknown))
