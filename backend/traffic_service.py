"""
Traffic service — TomTom Traffic API integration.

When TOMTOM_API_KEY is set:
  - Flow speeds are fetched from TomTom's Flow Segment Data API (one call per
    neighbourhood measurement point, cached for CACHE_TTL seconds).
  - Incidents are fetched from TomTom's Traffic Incidents v5 API (one bbox call,
    same cache window).
  - Heatmap points are synthesised from real congestion data so the map still
    shows a rich scatter, not just 10 dots.

When key is absent:
  - All methods return None; callers fall back to stream_processor simulation.

TomTom free tier: 2 500 requests / day.
With 10 neighbourhood points + 1 incident bbox call, refreshed every 2 minutes:
  11 calls × 720 refreshes/day = 7 920  → stay well under by caching 5 min for
  the default (2 min is available on paid plans).  CACHE_TTL is configurable.
"""
import asyncio
import os
import random
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import httpx

TOMTOM_API_KEY: Optional[str] = os.getenv("TOMTOM_API_KEY")

# Refresh interval — lower = fresher data but more API calls.
# 300 s (5 min):  11 × 288 = 3 168 calls/day  (safe on free tier)
# 120 s (2 min):  11 × 720 = 7 920 calls/day  (exceeds free tier)
CACHE_TTL: int = int(os.getenv("TOMTOM_CACHE_TTL", "300"))

# TomTom endpoints
_FLOW_URL     = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/json"
_INCIDENT_URL = "https://api.tomtom.com/traffic/services/5/incidentDetails"

# Boston bounding box: minLon, minLat, maxLon, maxLat
_BOSTON_BBOX = "-71.19,42.22,-70.99,42.44"

# One measurement point per neighbourhood (busy intersection / artery)
MEASUREMENT_POINTS: List[Dict] = [
    {"neighborhood": "Downtown / Financial District", "lat": 42.357, "lon": -71.057},
    {"neighborhood": "Back Bay",                      "lat": 42.350, "lon": -71.085},
    {"neighborhood": "Seaport / Innovation District", "lat": 42.352, "lon": -71.048},
    {"neighborhood": "South End",                     "lat": 42.341, "lon": -71.072},
    {"neighborhood": "Fenway / Kenmore",              "lat": 42.346, "lon": -71.097},
    {"neighborhood": "Charlestown",                   "lat": 42.379, "lon": -71.061},
    {"neighborhood": "East Boston",                   "lat": 42.371, "lon": -71.034},
    {"neighborhood": "South Boston",                  "lat": 42.339, "lon": -71.044},
    {"neighborhood": "Cambridge / Kendall",           "lat": 42.363, "lon": -71.088},
    {"neighborhood": "Roxbury / Mission Hill",        "lat": 42.329, "lon": -71.088},
]

# TomTom iconCategory → (emoji, label)
_INCIDENT_TYPES: Dict[int, Tuple[str, str]] = {
    1:  ("⚠️",  "Accident"),
    2:  ("🌫",  "Fog advisory"),
    3:  ("⚠️",  "Dangerous conditions"),
    4:  ("🌧",  "Rain advisory"),
    5:  ("🧊",  "Ice advisory"),
    6:  ("🚦",  "Traffic jam"),
    7:  ("🚧",  "Lane closed"),
    8:  ("🚫",  "Road closed"),
    9:  ("🚧",  "Road works"),
    10: ("💨",  "Wind advisory"),
    11: ("💧",  "Flooding"),
    14: ("🚗",  "Broken-down vehicle"),
}

# ── In-memory cache ────────────────────────────────────────────────────────────

_flow_cache: Dict      = {"data": None, "expires": 0.0}
_incident_cache: Dict  = {"data": None, "expires": 0.0}


# ── Public API ─────────────────────────────────────────────────────────────────

def is_available() -> bool:
    """Return True when a TomTom key is configured."""
    return bool(TOMTOM_API_KEY)


async def get_traffic_hotspots() -> Optional[List[Dict]]:
    """
    Return a list of heatmap point dicts, or None if no API key.

    Each dict has: lat, lon, intensity (1–20), avg_speed, neighborhood.
    When live, real per-neighbourhood speeds are used; points are scattered
    synthetically so the heatmap looks rich, not just 10 dots.
    """
    if not TOMTOM_API_KEY:
        return None

    nb_data = await _get_flow_data()
    if nb_data is None:
        return None

    return _expand_to_heatmap(nb_data)


async def get_neighborhood_summary() -> Optional[List[Dict]]:
    """
    Return [{neighborhood, avg_speed, status, free_flow_speed, source}], or None.
    Sorted slowest-first (matches stream_processor's ordering).
    """
    if not TOMTOM_API_KEY:
        return None

    nb_data = await _get_flow_data()
    if nb_data is None:
        return None

    result = []
    for nb in nb_data:
        speed = nb["avg_speed"]
        status = _speed_to_status(speed)
        result.append({
            "neighborhood":    nb["neighborhood"],
            "avg_speed":       round(speed, 1),
            "free_flow_speed": nb.get("free_flow_speed", 50),
            "status":          status,
            "source":          "live",
        })

    return sorted(result, key=lambda x: x["avg_speed"])


async def get_incidents() -> Optional[List[Dict]]:
    """
    Return incident dicts in stream_processor format, or None if no API key.
    Each dict has: type, text, neighborhood, lat, lon, timestamp.
    """
    if not TOMTOM_API_KEY:
        return None

    return await _get_incident_data()


# ── Internal — flow ────────────────────────────────────────────────────────────

async def _get_flow_data() -> Optional[List[Dict]]:
    """Return cached neighbourhood flow data, refreshing if stale."""
    now = time.monotonic()
    if _flow_cache["expires"] > now and _flow_cache["data"] is not None:
        return _flow_cache["data"]

    data = await _fetch_flow_all()
    if data:
        _flow_cache["data"]    = data
        _flow_cache["expires"] = now + CACHE_TTL
    return data


async def _fetch_flow_all() -> Optional[List[Dict]]:
    """Query TomTom flow for every measurement point concurrently."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        tasks = [_fetch_flow_point(client, pt) for pt in MEASUREMENT_POINTS]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    valid = [r for r in results if isinstance(r, dict)]
    if not valid:
        return None
    return valid


async def _fetch_flow_point(client: httpx.AsyncClient, pt: Dict) -> Dict:
    """Single TomTom flow segment call for one lat/lon."""
    resp = await client.get(
        _FLOW_URL,
        params={
            "key":   TOMTOM_API_KEY,
            "point": f"{pt['lat']},{pt['lon']}",
            "unit":  "MPH",
        },
    )
    resp.raise_for_status()
    seg = resp.json().get("flowSegmentData", {})
    return {
        "neighborhood":    pt["neighborhood"],
        "lat":             pt["lat"],
        "lon":             pt["lon"],
        "avg_speed":       seg.get("currentSpeed", 30),
        "free_flow_speed": seg.get("freeFlowSpeed", 50),
        "road_closure":    seg.get("roadClosure", False),
    }


# ── Internal — incidents ───────────────────────────────────────────────────────

async def _get_incident_data() -> Optional[List[Dict]]:
    now = time.monotonic()
    if _incident_cache["expires"] > now and _incident_cache["data"] is not None:
        return _incident_cache["data"]

    data = await _fetch_incidents()
    if data is not None:
        _incident_cache["data"]    = data
        _incident_cache["expires"] = now + CACHE_TTL
    return data


async def _fetch_incidents() -> Optional[List[Dict]]:
    fields = (
        "{incidents{type,geometry{type,coordinates},"
        "properties{id,iconCategory,magnitudeOfDelay,"
        "events{description,code},"
        "startTime,endTime,from,to}}}"
    )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                _INCIDENT_URL,
                params={
                    "key":        TOMTOM_API_KEY,
                    "bbox":       _BOSTON_BBOX,
                    "language":   "en-GB",
                    "projection": "EPSG4326",
                    "fields":     fields,
                },
            )
            resp.raise_for_status()
            raw = resp.json()
    except Exception as exc:
        print(f"[TrafficService] Incident fetch error: {exc}")
        return None

    incidents = []
    for feat in raw.get("incidents", []):
        props = feat.get("properties", {})
        geom  = feat.get("geometry", {})
        coords = geom.get("coordinates")
        if not coords:
            continue

        # Extract a representative lon/lat from any GeoJSON geometry type
        geo_type = geom.get("type", "")
        try:
            if geo_type == "Point":
                lon, lat = coords[0], coords[1]
            elif geo_type in ("LineString", "MultiPoint"):
                # coords = [[lon, lat], [lon, lat], ...]
                mid = coords[len(coords) // 2]
                lon, lat = mid[0], mid[1]
            elif geo_type == "MultiLineString":
                # coords = [[[lon, lat], ...], ...]
                seg = coords[0]
                mid = seg[len(seg) // 2]
                lon, lat = mid[0], mid[1]
            else:
                continue  # skip unknown geometry
        except (IndexError, TypeError):
            continue

        cat    = props.get("iconCategory", 6)
        emoji, label = _INCIDENT_TYPES.get(cat, ("⚠️", "Traffic incident"))
        events = props.get("events", [])
        detail = events[0].get("description", "") if events else ""
        from_  = props.get("from", "")
        to_    = props.get("to", "")

        loc = f"{from_} → {to_}" if from_ and to_ else ""
        text = f"{emoji} {label}{': ' + detail if detail else ''}{' — ' + loc if loc else ''}"

        incidents.append({
            "type":         "incident",
            "text":         text.strip(),
            "neighborhood": _nearest_neighborhood(lat, lon),
            "lat":          lat,
            "lon":          lon,
            "timestamp":    datetime.now().isoformat(),
            "source":       "live",
        })

    return incidents


# ── Helpers ────────────────────────────────────────────────────────────────────

def _speed_to_status(speed: float) -> str:
    if speed < 10:  return "severe"
    if speed < 20:  return "heavy"
    if speed < 35:  return "moderate"
    return "clear"


def _expand_to_heatmap(nb_data: List[Dict]) -> List[Dict]:
    """
    Convert neighbourhood-level TomTom speeds into scattered heatmap points.
    More congested neighbourhoods produce more points at the real measured speed.
    """
    points = []
    for nb in nb_data:
        speed         = nb["avg_speed"]
        free_flow     = nb.get("free_flow_speed", 50) or 50
        congestion    = max(0.0, 1.0 - speed / free_flow)
        n_points      = max(3, int(congestion * 30) + 4)  # 4–34 points
        spread        = 0.008

        for _ in range(n_points):
            jitter_speed = max(1.0, speed + random.uniform(-4, 4))
            points.append({
                "lat":          nb["lat"] + random.uniform(-spread, spread),
                "lon":          nb["lon"] + random.uniform(-spread, spread),
                "intensity":    max(1, min(20, round(congestion * 20))),
                "avg_speed":    round(jitter_speed, 1),
                "neighborhood": nb["neighborhood"],
            })
    return points


def _nearest_neighborhood(lat: float, lon: float) -> str:
    """Return the name of the closest measurement point."""
    best, best_d = "Boston", float("inf")
    for pt in MEASUREMENT_POINTS:
        d = (pt["lat"] - lat) ** 2 + (pt["lon"] - lon) ** 2
        if d < best_d:
            best_d, best = d, pt["neighborhood"]
    return best
