import requests
from app.agent.tools.geocode_location import BASE_URL
from app.agent.tools import http
from app.agent.tools.http import check


def select_route(route_id: int) -> dict:
    """Mark a specific route as the trip's chosen route."""
    response = requests.post(
        f"{BASE_URL}/routes/select/{route_id}",
        headers=http.headers(internal=True),
        # a new connection to a remote database can take several seconds on its own
        timeout=http.timeout(30),
    )
    check(response)
    return response.json()


TOOL_SCHEMA = {
    "name": "select_route",
    "description": (
        "Marks one of the generated routes as the user's chosen route. Only when the user has asked to select, choose "
        "or lock in a route; asking for a scenic or fastest trip to be planned is not that."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"route_id": {"type": "integer"}},
        "required": ["route_id"],
        "additionalProperties": False,
    },
}
