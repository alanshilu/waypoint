import re
from urllib import parse, request

from app.core.config import settings
from app.services import ors_http

# Seconds for one geocoding attempt, and for all attempts of one lookup together (timeouts, 429 and 5xx are
# retried). A reverse lookup has a smaller budget: it only names a stop, and falls back to its coordinates.
GEOCODE_TIMEOUT_S = 10
GEOCODE_RETRY_BUDGET_S = 35
REVERSE_GEOCODE_RETRY_BUDGET_S = 15

# The key goes in a header, so it is never part of a URL that could be logged
HEADERS = {"Authorization": settings.ors_api_key, "Accept": "application/json"}

# USPS codes and the names the geocoder gives as a result's region
US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
_STATE_NAMES = {name.lower(): name for name in US_STATES.values()} | {"washington dc": "District of Columbia",
                                                                    "washington d.c.": "District of Columbia"}


def state_named(query: str) -> str | None:
    """
    The US state a place search names, or None: "Acadia National Park, ME" -> "Maine". Read only after a comma
    ("Bar Harbor, Maine", "Bar Harbor, ME 04609, USA") or as a last two capitals ("Portland OR"), so "Mount
    Washington" and "Kansas City" name no state.
    """
    parts = [p.strip() for p in query.split(",") if p.strip()]
    if parts and parts[-1].lower().replace(".", "") in ("usa", "us", "united states", "united states of america"):
        parts = parts[:-1]
    if len(parts) >= 2:
        last = re.sub(r"\s+\d{5}(?:-\d{4})?$", "", parts[-1])  # a ZIP code after the state
        code = last.upper().replace(".", "")  # "ME", "D.C."
        return US_STATES.get(code) or _STATE_NAMES.get(last.lower())
    code = re.search(r"\S\s+([A-Z]{2})$", query.strip())
    return US_STATES.get(code.group(1)) if code else None


def search_address(query: str) -> list[dict]:
    """
    Converts a human-readable address into a list of possible coordinate matches. When the query names a US state,
    matches in that state come first: the geocoder ranks "Acadia Park, Massachusetts" above "Acadia National Park,
    Maine" for "Acadia National Park, ME".
    """
    # URL encode the query (e.g., "New York" -> "New%20York")
    encoded_query = parse.quote(query)
    req = request.Request(f"{ors_http.GEOCODE_URL}/search?text={encoded_query}", headers=HEADERS)

    # Raises ors_http.OrsError
    data = ors_http.open_json(req, timeout=GEOCODE_TIMEOUT_S, budget_s=GEOCODE_RETRY_BUDGET_S,
                              what=f"the place search for {query!r}", opener=request.urlopen)

    results = []

    # ORS returns a GeoJSON FeatureCollection
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        coords = feature.get("geometry", {}).get("coordinates", [0, 0])

        # Build a clean, human-readable label (e.g., "San Francisco, California, USA")
        label_parts = [
            props.get("name"),
            props.get("region"),
            props.get("country")
        ]
        clean_label = ", ".join([p for p in label_parts if p])

        results.append({
            "label": clean_label or props.get("label", "Unknown Location"),
            "lon": coords[0],
            "lat": coords[1],
            "confidence": props.get("confidence", 0), # Helps frontend sort best matches
            "region": props.get("region"),
        })

    state = state_named(query)
    if state:
        results.sort(key=lambda r: r["region"] != state)  # stable: the geocoder's order otherwise
    return results


def near_label(lat: float, lon: float) -> str:
    """The name used when a point cannot be reverse geocoded. Never a guessed place name."""
    return f"near {lat:.3f},{lon:.3f}"


def reverse_geocode(lat: float, lon: float) -> str:
    """
    Names the town or area at a point via OpenRouteService, e.g.
    "Fort Stockton, Texas, United States". Returns near_label(lat, lon) on any
    failure or empty result, so a name always comes from the geocoder or is
    plainly a coordinate.
    """
    query = parse.urlencode({
        "point.lat": lat,
        "point.lon": lon,
        "size": 1,
        "layers": "locality,localadmin,county",
    })
    req = request.Request(
        f"{ors_http.GEOCODE_URL}/reverse?{query}",
        headers=HEADERS,
    )
    try:
        data = ors_http.open_json(req, timeout=GEOCODE_TIMEOUT_S, budget_s=REVERSE_GEOCODE_RETRY_BUDGET_S,
                                  what="naming a stop", opener=request.urlopen)
        props = data["features"][0]["properties"]
    except Exception:  # noqa: BLE001 - any failure falls back to coordinates
        return near_label(lat, lon)

    parts = [props.get("locality") or props.get("localadmin") or props.get("name"), props.get("region"),
             props.get("country")]
    label = ", ".join(dict.fromkeys(p for p in parts if p))
    return label or near_label(lat, lon)
