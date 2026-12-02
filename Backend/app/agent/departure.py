"""
A question about when to leave needs more than one start day. Asked "when is the best time this week to leave?", the
agent once planned a single start and said it hadn't compared others. When the user asks when or which day to leave
and the answer rests on fewer than MIN_START_DAYS start days, the agent is sent back once to plan more
(orchestrator.py).

A heuristic over the words of the user's message: "when should we leave?", "which day is best to go?", "best time to
head out". A message that gives the time ("when we leave tomorrow at 8, where do we stop?") isn't a question about it.
"""

from __future__ import annotations

import re

from app.agent.history import APP_CHECK
from app.agent.selection import APP_CONTEXT

MIN_START_DAYS = 2
_LEAVE = r"(?:leave|leaving|depart|departing|go|head out|set off|set out|start|hit the road)"
ASKS_WHEN = re.compile(
    rf"\bwhen(?:'s|\s+(?:is|should|would|could|can|do|does|to|are|will|might))\b[^.?!\n]{{0,60}}\b{_LEAVE}\b"
    rf"|\b(?:which|what|best|better|ideal)\s+(?:day|days|date|time|morning)\b[^.?!\n]{{0,60}}\b{_LEAVE}\b"
    rf"|\b{_LEAVE}\b[^.?!\n]{{0,40}}\b(?:which|what)\s+(?:day|date)\b",
    re.I)


def asks_when_to_leave(message: str) -> bool:
    """Whether the user's message asks when, or which day, to leave."""
    return bool(ASKS_WHEN.search(APP_CONTEXT.sub("", message)))


def start_days(steps) -> list[str]:
    """The start dates of this turn's plan_stops results, in order, each once."""
    days = [str(s.full_result.get("start") or "")[:10] for s in steps
            if s.tool == "plan_stops" and s.error is None and isinstance(s.full_result, dict)]
    return list(dict.fromkeys(d for d in days if d))


def compare_note(days: list[str]) -> str:
    planned = f"one start day ({days[0]})" if len(days) == 1 else "no start day"
    return (f"{APP_CHECK} the user asked when to leave, and you planned {planned}. The user has not seen your answer. "
            "Call plan_stops again with start set to other days, at least three in all unless the user named fewer, "
            "within the 15 days the forecasts cover, then answer comparing them.]")
