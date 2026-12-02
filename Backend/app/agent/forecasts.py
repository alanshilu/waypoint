"""
Weather is judged on arrival dates, and only plan_stops gives them (with each stop's forecast already attached). So
get_weather_forecast runs only once a plan_stops call in the conversation has succeeded; before that it is refused,
with a reason the model can act on. Live, 2026-12-02: asked only to compare two routes, the agent fetched an undated
forecast for the destination, used none of it, and told the user it hadn't checked the weather.
"""

from __future__ import annotations

REFUSED = ("not run: weather is judged on arrival dates, and no plan_stops result in this conversation gives one. "
           "Call plan_stops first (its stops already carry the forecast for their arrival dates), or leave weather out "
           "of the answer")


def _get(block, key):
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def planned_stops(messages: list) -> bool:
    """Whether a plan_stops call in the conversation returned without an error."""
    calls: set[str] = set()
    for message in messages:
        content = _get(message, "content")
        if not isinstance(content, list):
            continue
        for block in content:
            if _get(block, "type") == "tool_use" and _get(block, "name") == "plan_stops":
                calls.add(_get(block, "id"))
            elif (_get(block, "type") == "tool_result" and _get(block, "tool_use_id") in calls
                  and not _get(block, "is_error")):
                return True
    return False


def refuse_weather_before_plan(messages: list, args: dict | None = None) -> str | None:
    return None if planned_stops(messages) else REFUSED
