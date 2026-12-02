import requests

from app.agent.tools import http
from app.agent.tools.geocode_location import BASE_URL
from app.agent.tools.http import check

# Connect timeout; the read waits for OpenStreetMap however long it takes, up to the end of the agent turn
CONNECT_TIMEOUT_S = 10


def find_places(points: list[dict]) -> dict:
    """Campsites and places to eat near the trip's stops, ranked, from OpenStreetMap."""
    if not points:
        # the backend would refuse it with a validation error the model can't act on
        return {"error": "No points were given, so nothing was searched. Places found earlier in this turn still "
                         "stand. To search, pass each plan_stops stop or lunch stop with its id, lat, lon and kinds."}
    response = requests.post(f"{BASE_URL}/places/search", json={"points": points}, headers=http.headers(),
                             timeout=(CONNECT_TIMEOUT_S, http.timeout(None)))
    if response.status_code in (400, 422):
        return {"error": response.json().get("detail", response.text)}
    check(response)
    result = response.json()
    groups = result.get("groups") or []
    failed = [g for g in groups if g.get("source") == "none" and g.get("note")]
    if groups and len(failed) == len(groups):
        # every search failed (each group says why): a failed call, not an empty answer
        return {"error": f"Place search failed: {failed[0]['note']}"}
    return result


TOOL_SCHEMA = {
    "name": "find_places",
    "description": (
        "Finds places to stay (kind 'stay', within about 15 miles: campgrounds, RV parks, hotels, motels, guest "
        "houses, hostels, cabins and vacation rentals) and places to eat (kind 'food', within about 3 miles, or 12 "
        "when nothing is closer; the group's radius_mi and note say which) near points on the trip, from "
        "OpenStreetMap. One call takes every point: each overnight stop from plan_stops with kinds "
        "['stay', 'food'], and each lunch stop from plan_stops (lunch_stops) with kinds ['food']. Returns one "
        "group per point and kind, its places ranked best first, each with an id, name, category (camp_site, "
        "motel, hotel...), distance_mi from the point and facts taken from OpenStreetMap (its type first, then "
        "e.g. toilets, showers, tents allowed, brand, stars, wifi, cuisine, hours). A group may be empty, or carry "
        "a note when the search was unavailable."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "points": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "near": {"type": "string", "description": "The plan_stops stop id or lunch_stops id"},
                        "lat": {"type": "number"},
                        "lon": {"type": "number"},
                        "kinds": {"type": "array", "items": {"type": "string", "enum": ["stay", "food"]}},
                    },
                    "required": ["near", "lat", "lon", "kinds"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["points"],
        "additionalProperties": False,
    },
}
