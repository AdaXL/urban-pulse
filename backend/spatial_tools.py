"""
Boston neighborhood data and spatial analysis utilities.
Polygons are simplified but geographically accurate (lon, lat GeoJSON order).
"""
from typing import List, Dict, Any
import math

# ---------------------------------------------------------------------------
# Boston neighborhood definitions (GeoJSON: [lon, lat] coordinate order)
# ---------------------------------------------------------------------------

NEIGHBORHOODS = {
    "Downtown / Financial District": {
        "polygon": [
            [-71.063, 42.353], [-71.048, 42.353], [-71.048, 42.362],
            [-71.063, 42.362], [-71.063, 42.353]
        ],
        "center": [-71.0555, 42.3575],
        "flood_risk": "moderate",
        "congestion_base": 0.8,   # 0-1 base congestion score
    },
    "Back Bay": {
        "polygon": [
            [-71.092, 42.344], [-71.071, 42.344], [-71.071, 42.355],
            [-71.092, 42.355], [-71.092, 42.344]
        ],
        "center": [-71.0815, 42.3495],
        "flood_risk": "high",   # Historical bay — low elevation
        "congestion_base": 0.65,
    },
    "Seaport / Innovation District": {
        "polygon": [
            [-71.052, 42.346], [-71.034, 42.346], [-71.034, 42.358],
            [-71.052, 42.358], [-71.052, 42.346]
        ],
        "center": [-71.043, 42.352],
        "flood_risk": "high",   # Landfill — floods during heavy rain
        "congestion_base": 0.7,
    },
    "South End": {
        "polygon": [
            [-71.082, 42.334], [-71.060, 42.334], [-71.060, 42.348],
            [-71.082, 42.348], [-71.082, 42.334]
        ],
        "center": [-71.071, 42.341],
        "flood_risk": "low",
        "congestion_base": 0.5,
    },
    "Fenway / Kenmore": {
        "polygon": [
            [-71.105, 42.341], [-71.091, 42.341], [-71.091, 42.352],
            [-71.105, 42.352], [-71.105, 42.341]
        ],
        "center": [-71.098, 42.3465],
        "flood_risk": "low",
        "congestion_base": 0.45,
    },
    "Charlestown": {
        "polygon": [
            [-71.073, 42.372], [-71.053, 42.372], [-71.053, 42.385],
            [-71.073, 42.385], [-71.073, 42.372]
        ],
        "center": [-71.063, 42.3785],
        "flood_risk": "low",
        "congestion_base": 0.4,
    },
    "East Boston": {
        "polygon": [
            [-71.038, 42.364], [-70.995, 42.364], [-70.995, 42.384],
            [-71.038, 42.384], [-71.038, 42.364]
        ],
        "center": [-71.0165, 42.374],
        "flood_risk": "high",   # Tidal / airport area
        "congestion_base": 0.55,
    },
    "South Boston": {
        "polygon": [
            [-71.052, 42.330], [-71.018, 42.330], [-71.018, 42.352],
            [-71.052, 42.352], [-71.052, 42.330]
        ],
        "center": [-71.035, 42.341],
        "flood_risk": "moderate",
        "congestion_base": 0.6,
    },
    "Cambridge / Kendall": {
        "polygon": [
            [-71.103, 42.360], [-71.073, 42.360], [-71.073, 42.378],
            [-71.103, 42.378], [-71.103, 42.360]
        ],
        "center": [-71.088, 42.369],
        "flood_risk": "low",
        "congestion_base": 0.5,
    },
    "Roxbury / Mission Hill": {
        "polygon": [
            [-71.105, 42.318], [-71.075, 42.318], [-71.075, 42.340],
            [-71.105, 42.340], [-71.105, 42.318]
        ],
        "center": [-71.09, 42.329],
        "flood_risk": "low",
        "congestion_base": 0.35,
    },
}

# ---------------------------------------------------------------------------
# Key transit choke-points (used for delay analysis)
# ---------------------------------------------------------------------------

TRANSIT_CHOKEPOINTS = [
    {"name": "Callahan / Sumner Tunnel", "lat": 42.368, "lon": -71.036, "flood_sensitive": True},
    {"name": "Ted Williams Tunnel", "lat": 42.349, "lon": -71.032, "flood_sensitive": True},
    {"name": "I-93 South Expressway (South Station)", "lat": 42.351, "lon": -71.055, "flood_sensitive": False},
    {"name": "Mass Ave Bridge", "lat": 42.348, "lon": -71.094, "flood_sensitive": True},
    {"name": "MBTA Green Line – Kenmore", "lat": 42.348, "lon": -71.096, "flood_sensitive": False},
    {"name": "MBTA Red Line – Park Street", "lat": 42.356, "lon": -71.062, "flood_sensitive": False},
    {"name": "South Station Hub", "lat": 42.352, "lon": -71.055, "flood_sensitive": True},
]

# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def find_impacted_areas(condition: str) -> List[Dict[str, Any]]:
    """
    Return neighborhood polygons and metadata for the given weather condition.
    Uses flood_risk ratings from NEIGHBORHOODS.
    """
    condition_lower = condition.lower()
    impacted = []

    if any(w in condition_lower for w in ("rain", "flood", "storm", "drizzle", "thunderstorm")):
        risk_map = {"high": "critical", "moderate": "elevated", "low": "minor"}
        for name, info in NEIGHBORHOODS.items():
            raw_risk = info["flood_risk"]
            if raw_risk in ("high", "moderate"):
                impacted.append({
                    "id": name.lower().replace(" / ", "_").replace(" ", "_"),
                    "name": name,
                    "polygon": info["polygon"],
                    "risk_level": risk_map[raw_risk],
                    "flood_risk": raw_risk,
                    "center": info["center"],
                })
    elif any(w in condition_lower for w in ("snow", "ice", "blizzard")):
        for name, info in NEIGHBORHOODS.items():
            impacted.append({
                "id": name.lower().replace(" / ", "_").replace(" ", "_"),
                "name": name,
                "polygon": info["polygon"],
                "risk_level": "elevated",
                "flood_risk": "low",
                "center": info["center"],
            })

    return impacted


def get_affected_chokepoints(condition: str) -> List[Dict]:
    """Return transit chokepoints affected by the weather condition."""
    condition_lower = condition.lower()
    is_flood = any(w in condition_lower for w in ("rain", "flood", "storm", "drizzle", "thunderstorm"))

    if is_flood:
        return [cp for cp in TRANSIT_CHOKEPOINTS if cp["flood_sensitive"]]
    return TRANSIT_CHOKEPOINTS[:3]  # general congestion points for any condition


def calculate_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in km."""
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def point_in_polygon(lon: float, lat: float, polygon: List[List[float]]) -> bool:
    """Ray-casting point-in-polygon test. Polygon uses [lon, lat] GeoJSON order."""
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i][0], polygon[i][1]
        xj, yj = polygon[j][0], polygon[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside
