"""
Finds place names and clock times in an answer that nothing the model was given mentions: no tool result, no user
message. The prompt forbids them, but a model that knows the map can still write "lunch near Lost Hills" when the
tools only said "Kern County", or "leaving by 9:00" when the plan starts at 8:00. The agent sends such an answer back
once (orchestrator.py), and the evals check for both.

Clock times must match to the minute. A time in words ("early afternoon") or a bare hour ("by 9") is not read.

Place names are a heuristic: it reads capitalised names after a word of place ("near", "in", "at", "through"...). It can't see a
place named another way ("Lost Hills is a good stop"), and a name is grounded if it appears anywhere in the sources.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

# After one of these, a capitalised phrase is taken as a place
CUE = (r"(?:near|nearby|in|at|around|through|past|outside|toward|towards|beyond|via|reach|reaches|reaching|into|"
       r"leaving|passing|between|across|from|to)")
# A name: up to five capitalised words on one line, with "of", "de", "la"... allowed inside ("Truth or Consequences")
# (a full stop only inside an abbreviation, so a name never runs into the next sentence)
_WORD = r"(?:(?:St|Ste|Mt|Ft|Pt)\.|[A-Z][\w'’-]*)"
NAME = rf"{_WORD}(?:[ \t]+(?:(?:of|or|de|del|la|the)[ \t]+)?{_WORD}){{0,4}}"
PLACE_AFTER_CUE = re.compile(rf"\b(?i:{CUE})[ \t]+(?:the[ \t]+)?({NAME})")

# Capitalised words that aren't places on their own, or that lead a name without being part of it
NOT_PLACES = {
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "today", "tomorrow", "january",
    "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "day", "days", "night",
    "nights", "stop", "stops", "lunch", "dinner", "breakfast", "the", "a", "an", "i", "you", "your", "fastest",
    "scenic", "route", "routes", "openstreetmap", "google", "maps", "google maps", "waypoint", "north", "south",
    "east", "west", "central", "northern", "southern", "eastern", "western", "am", "pm", "hwy", "highway", "interstate",
    "us", "u.s", "usa", "united states", "fahrenheit", "celsius", "one", "two", "three", "four", "five", "first",
    "second", "third", "rv", "rvs", "wifi", "blm",
}
# Words joining parts of a long name, dropped when they're left at an end
JOINERS = {"of", "or", "de", "del", "la", "the"}


def normalise(text: str) -> str:
    """Lower case, without accents or punctuation, with " " around every word, so names compare as whole words."""
    # tool results reach the model as JSON, where é is é
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()
    text = re.sub(r"['’]s\b", "", text)
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.replace("'", "").replace("’", ""))) + " "


def _trim(words: list[str]) -> list[str]:
    """Without leading or trailing words that aren't part of a place's name ("Night", "December", "North")."""
    while words and (words[0].lower().rstrip(".,") in NOT_PLACES or words[0].lower() in JOINERS):
        words = words[1:]
    while words and (words[-1].lower().rstrip(".,") in NOT_PLACES or words[-1].lower() in JOINERS):
        words = words[:-1]
    return words


def _grounded(words: list[str], sources: str) -> bool:
    name = normalise(" ".join(words))
    if not name.strip() or name in sources:
        return True
    # "San Benito County California": two known names side by side (never single words of an unknown one)
    if len(words) >= 3:
        return any(
            normalise(" ".join(words[:i])) in sources and (normalise(" ".join(_trim(words[i:]))) in sources)
            for i in range(1, len(words)) if max(i, len(words) - i) >= 2)
    return False


def ungrounded_places(text: str, sources: Iterable[str]) -> list[str]:
    """The place names in text that no source mentions, in order, each once."""
    known = normalise(" ".join(sources))
    out: list[str] = []
    for match in PLACE_AFTER_CUE.finditer(text):
        words = _trim(re.sub(r"[.,'’]+$", "", match.group(1)).split())
        # road numbers (I-5, US-101, CA) and other acronyms aren't checked
        words = [w for w in words if not re.fullmatch(r"[A-Z0-9.-]{1,4}|[A-Z]+-\d+\w*", w)] if len(words) == 1 else words
        if not words:
            continue
        name = re.sub(r"['’]s$", "", " ".join(words))
        if name not in out and not _grounded(words, known):
            out.append(name)
    return out


# An ISO date-time with its UTC offset, which is not a time of day: 2026-12-02T08:00-05:00
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")
# "9:00", "9:00 pm", "9 p.m.", and 08:00-21:00 in opening hours
CLOCK_TIME = re.compile(r"(?<![\d:.])(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b|(?<![\d:.])(\d{1,2}):(\d{2})(?![\d:])", re.I)


def _clock_times(text: str) -> list[tuple[str, tuple[int, int]]]:
    """Each clock time in text, as written and as (hour, minute) on a 24-hour clock."""
    out = []
    for m in CLOCK_TIME.finditer(text):
        hour, minute, half = int(m.group(1) or m.group(4)), int(m.group(2) or m.group(5) or 0), (m.group(3) or "").lower()
        if half:
            hour = hour % 12 + (12 if half == "p" else 0)
        out.append((m.group(0).strip(), (hour, minute)))
    return out


def ungrounded_times(text: str, sources: Iterable[str]) -> list[str]:
    """The clock times in text that no source gives, in order, each once."""
    given = " ".join(sources)
    known = {(int(m.group(1)), int(m.group(2))) for m in ISO_TIME.finditer(given)}
    known |= {time for _, time in _clock_times(ISO_TIME.sub(" ", given))}
    if re.search(r"\bnoon\b", given, re.I):
        known.add((12, 0))
    if re.search(r"\bmidnight\b", given, re.I):
        known |= {(0, 0), (24, 0)}
    return list(dict.fromkeys(shown for shown, time in _clock_times(text) if time not in known))
