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


def search_address(query: str) -> list[dict]:
    """
    Converts a human-readable address into a list of possible coordinate matches.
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
            "confidence": props.get("confidence", 0) # Helps frontend sort best matches
        })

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
