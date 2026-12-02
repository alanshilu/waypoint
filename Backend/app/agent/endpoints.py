"""
create_trip saves a trip, so both of its ends must be places the conversation gave: a geocode_location result (or any
tool result with lat and lon), or a trip the app context describes ("(40.68295, -73.97080)"). Live, 2026-12-03: with
its answer already complete, the agent created a trip named "x" from 0,0 to 0,0, and it was saved.
"""

from __future__ import annotations

import json
import re

from app.agent.history import APP_CHECK

# within about a kilometre: geocoded coordinates are copied, not retyped
TOLERANCE_DEG = 0.01
PAIR_IN_TEXT = re.compile(r"\((-?\d{1,3}(?:\.\d+)?),\s*(-?\d{1,3}(?:\.\d+)?)\)")
ENDS = (("origin", "origin_lat", "origin_lon"), ("destination", "destination_lat", "destination_lon"))


def _pairs_in(value, out: list[tuple[float, float]]) -> None:
    if isinstance(value, dict):
        lat, lon = value.get("lat"), value.get("lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            out.append((float(lat), float(lon)))
        for v in value.values():
            _pairs_in(v, out)
    elif isinstance(value, list):
        for v in value:
            _pairs_in(v, out)


def known_points(messages: list) -> list[tuple[float, float]]:
    """Every (lat, lon) a tool returned or a user message (the app context) gave."""
    out: list[tuple[float, float]] = []
    for message in messages:
        if (message.get("role") if isinstance(message, dict) else getattr(message, "role", None)) != "user":
            continue
        content = message["content"] if isinstance(message, dict) else message.content
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            if not isinstance(block, dict) or block.get("is_error"):
                continue
            text = block.get("content") if block.get("type") == "tool_result" else block.get("text")
            if not isinstance(text, str) or text.startswith(APP_CHECK):
                continue
            out += [(float(a), float(b)) for a, b in PAIR_IN_TEXT.findall(text)]
            try:
                _pairs_in(json.loads(text), out)
            except ValueError:
                pass
    return out


def refuse_unknown_endpoints(messages: list, args: dict | None = None) -> str | None:
    points = known_points(messages)
    unknown = []
    for end, lat_key, lon_key in ENDS:
        lat, lon = (args or {}).get(lat_key), (args or {}).get(lon_key)
        if not any(abs(lat - a) <= TOLERANCE_DEG and abs(lon - b) <= TOLERANCE_DEG for a, b in points
                   if isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            unknown.append(end)
    if not unknown:
        return None
    return (f"not run: the {' and '.join(unknown)} coordinates aren't from geocode_location or the app context. "
            "Geocode both places first and pass their labels and coordinates exactly; nothing was saved")
