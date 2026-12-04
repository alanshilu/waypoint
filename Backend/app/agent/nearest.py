"""
A place called the "nearest" or "closest" must have no closer place of that kind in its find_places group. Live,
2026-12-04 (sf-la-nearest, twelfth full run): "The nearest campground on the plan is still Laguna Mountain
Campground", 4.5 mi from the stop, when Sweetwater Laguna Mountain Campground was 3.4 mi.

The orchestrator sends such an answer back once, naming the closer place; eval check k (evals/checks.py) grades
saved runs with the same rules. A narrowed claim ("nearest campground that allows RVs") isn't judged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import NamedTuple

from app.agent.history import APP_CHECK

NEAREST = re.compile(r"\b(?:nearest|closest)\b", re.I)
DISTANCE_MI = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:mi\b|miles?\b)", re.I)
CAMP_CATEGORIES = {"camp_site", "caravan_site"}
ROOM_CATEGORIES = {"hotel", "motel", "guest_house", "hostel", "chalet", "apartment"}
# What "nearest X" ranges over: the word X, then the kind of group and the categories it means (None: all of them)
NEAREST_NOUNS = [
    (r"camp(?:ground|grounds|site|sites|ing)?", "stay", CAMP_CATEGORIES),
    (r"rv parks?", "stay", {"caravan_site"}),
    (r"motels?", "stay", {"motel"}),
    (r"hotels?", "stay", {"hotel"}),
    (r"rooms?", "stay", ROOM_CATEGORIES),
    (r"lodging|accommodation|places? to (?:stay|sleep|camp)", "stay", None),
    (r"restaurants?", "food", {"restaurant"}),
    (r"cafes?", "food", {"cafe"}),
    (r"food|places? to eat|meals?", "food", None),
    (r"places?|options?|ones?|stops?", None, None),
]
# Words between "nearest" and its noun that don't narrow it ("nearest listed night 1 campground")
PLAIN_WORDS = {"the", "listed", "available", "found", "night", "day", "one", "two", "three", "first", "second", "third",
               "overnight", "lunch", "known", "a", "an"}
# After the noun, these narrow the claim ("nearest campground that allows tents"), which isn't judged
QUALIFIERS = re.compile(r"^\s*(?:that|which|with|where|allowing|offering|taking|for)\b", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?;])\s+")


class WrongNearest(NamedTuple):
    said: str  # what was called nearest: a place name, a distance ("4.5 mi") or "place <id>"
    closer: dict  # the closer place, as find_places gave it
    text: str  # the sentence or place reason that says it

    def describe(self) -> str:
        return f"{self.said} called nearest, but {self.closer['name']} is {self.closer['distance_mi']} mi away"


def nearest_claim(sentence: str, match: re.Match):
    """(group kind or None, categories or None) that a "nearest ..." ranges over, or None when it can't be judged."""
    rest = sentence[match.end():]
    best = None
    for pattern, kind, categories in NEAREST_NOUNS:
        m = re.search(rf"\b(?:{pattern})\b", rest, re.I)
        if m and (best is None or m.start() < best[0].start()):
            best = (m, kind, categories)
    if best is None or best[0].start() > 40:
        return None
    m, kind, categories = best
    between = re.findall(r"[a-z]+", rest[:m.start()].lower())
    if any(w not in PLAIN_WORDS for w in between) or QUALIFIERS.match(rest[m.end():]):
        return None
    return kind, categories


def short_name(name: str) -> str:
    return re.sub(r"\s*\(.*?\)", "", name).strip()


def _named_places(sentence: str, names: set[str]) -> list[tuple[int, str]]:
    """(position, name) of each place named, longest names first so one inside another isn't counted twice."""
    masked, found = sentence, []
    for name in sorted(names, key=len, reverse=True):
        i = masked.find(name)
        if name and i >= 0:
            found.append((i, name))
            masked = masked[:i] + "\0" * len(name) + masked[i + len(name):]
    return found


def claimed(sentence: str, match: re.Match, names: set[str]):
    """
    (what is called nearest, a test for it), or (None, None): the place before "is the nearest ...", otherwise the
    first place or distance after it ("the nearest campground is 4.5 mi away"), otherwise the last place before it.
    """
    named = sorted(_named_places(sentence, names))
    before = [name for at, name in named if at < match.start()]
    after = [(at, name) for at, name in named if at > match.start()]
    distance = DISTANCE_MI.search(sentence, match.end())
    if not (before and re.search(r"\b(?:is|are|was)\s+(?:the\s+)?$", sentence[:match.start()], re.I)):
        if distance and (not after or distance.start() < after[0][0]) and (after or not before):
            miles = float(distance.group(1))
            return distance.group(0), lambda p: abs(p["distance_mi"] - miles) < 0.051
        if after:
            before = [after[0][1]]
    if not before:
        return None, None
    name = before[-1]
    return name, lambda p: short_name(p["name"]) == name


def closer_than(groups: list[dict], is_claimed: Callable[[dict], bool], claim) -> dict | None:
    """The closer place that makes a "nearest" wrong: one in every group that has the claimed place, else None."""
    kind, categories = claim
    closer = None
    for group in groups:
        if kind and group.get("kind") != kind:
            continue
        pool = [p for p in group.get("places") or []
                if (categories is None or p.get("category") in categories) and p.get("distance_mi") is not None]
        found = [p for p in pool if is_claimed(p)]
        if not found:
            continue
        nearest = min(pool, key=lambda p: p["distance_mi"])
        if min(p["distance_mi"] for p in found) <= nearest["distance_mi"]:
            return None  # true of this stop
        closer = nearest
    return closer


def wrong_nearest(reply: str, places: Iterable[dict], groups: list[dict]) -> tuple[list[WrongNearest], list[str]]:
    """
    (each wrong "nearest" in the reply or in a place's reason, the sentences with a "nearest" that can't be judged).
    places: the answer's places, {"id", "reason"}. groups: every find_places group in the conversation.
    """
    wrong: list[WrongNearest] = []
    not_judged: list[str] = []
    names = {short_name(p["name"]) for g in groups for p in g.get("places") or [] if p.get("name")}
    if not names:
        return wrong, not_judged
    for sentence in SENTENCE_END.split(reply):
        for m in NEAREST.finditer(sentence):
            claim = nearest_claim(sentence, m)
            if claim is None:
                not_judged.append(sentence)
                continue
            name, is_claimed = claimed(sentence, m, names)
            closer = closer_than(groups, is_claimed, claim) if is_claimed else None
            if closer:
                wrong.append(WrongNearest(name, closer, sentence))
    for place in places:
        if not isinstance(place, dict):
            continue
        reason = str(place.get("reason") or "")
        m = NEAREST.search(reason)
        claim = nearest_claim(reason, m) if m else None
        closer = closer_than(groups, lambda p, pid=str(place.get("id")): str(p.get("id")) == pid, claim) if claim else None
        if closer:
            wrong.append(WrongNearest(f"place {place.get('id')}", closer, reason))
    return wrong, not_judged


def place_groups(messages: list) -> list[dict]:
    """Every find_places group in the conversation's successful tool results."""
    groups: list[dict] = []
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
                result = json.loads(text)
            except ValueError:
                continue
            if isinstance(result, dict) and isinstance(result.get("groups"), list):
                groups += [g for g in result["groups"] if isinstance(g, dict)]
    return groups
