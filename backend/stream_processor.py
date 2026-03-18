"""
Realistic Boston traffic stream simulator.

Vehicles are distributed across known neighborhoods with time-of-day patterns:
  - Morning rush  07-09: heavy inbound (North/South/West → Downtown)
  - Midday        10-15: moderate everywhere
  - Evening rush  16-19: heavy outbound
  - Night         20-06: light

Grid cells are ~500m (0.005°).  Congestion = low avg_speed + high density.
"""
import time
import random
import threading
from datetime import datetime
from typing import List, Dict

from backend.spatial_tools import NEIGHBORHOODS

# Incident types that can appear in the event feed
_INCIDENT_TYPES = [
    ("Vehicle accident", "⚠️"),
    ("Road closure", "🚧"),
    ("MBTA delay", "🚇"),
    ("Water main break", "💧"),
    ("Event crowd dispersal", "🎭"),
    ("Pedestrian signal malfunction", "🚦"),
]

_NEIGHBORHOOD_NAMES = list(NEIGHBORHOODS.keys())


class StreamProcessor:
    def __init__(self):
        self.latest_traffic_data: Dict[str, Dict] = {}
        self.latest_events: List[Dict] = []
        self.running = False
        self._lock = threading.Lock()
        self._tick = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        self.running = True
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()
        print("[StreamProcessor] started.")

    def stop(self):
        self.running = False

    # ------------------------------------------------------------------
    # Background simulation loop
    # ------------------------------------------------------------------

    def _run(self):
        while self.running:
            batch = self._generate_batch()
            self._process_batch(batch)
            self._tick += 1
            time.sleep(3)

    def _time_of_day_factor(self) -> float:
        """0.0 (quiet night) → 1.0 (peak rush)."""
        hour = datetime.now().hour
        if 7 <= hour <= 9:
            return 1.0
        if 16 <= hour <= 19:
            return 0.9
        if 10 <= hour <= 15:
            return 0.55
        return 0.2   # night

    def _generate_batch(self) -> List[Dict]:
        factor = self._time_of_day_factor()
        batch = []

        for name, info in NEIGHBORHOODS.items():
            center_lon, center_lat = info["center"]
            base_congestion = info["congestion_base"]

            # Number of vehicles in this neighborhood scales with rush factor
            n_vehicles = int(base_congestion * factor * random.randint(18, 35))

            for _ in range(n_vehicles):
                # Spread within ~1 km of center
                lat = center_lat + random.uniform(-0.009, 0.009)
                lon = center_lon + random.uniform(-0.009, 0.009)

                # Speed inversely related to congestion; add noise
                congestion = base_congestion * factor
                max_speed = max(5, 45 * (1 - congestion))
                speed = random.uniform(0, max_speed)

                batch.append({
                    "type": "vehicle",
                    "neighborhood": name,
                    "lat": lat,
                    "lon": lon,
                    "speed": speed,
                })

        # Random incidents every ~30 ticks (≈ 90 s)
        if self._tick % 10 == 0:
            itype, icon = random.choice(_INCIDENT_TYPES)
            nb = random.choice(_NEIGHBORHOOD_NAMES)
            info = NEIGHBORHOODS[nb]
            clon, clat = info["center"]
            batch.append({
                "type": "incident",
                "text": f"{icon} {itype} reported in {nb}",
                "neighborhood": nb,
                "lat": clat + random.uniform(-0.005, 0.005),
                "lon": clon + random.uniform(-0.005, 0.005),
                "timestamp": datetime.now().isoformat(),
            })

        return batch

    def _process_batch(self, batch: List[Dict]):
        temp_traffic: Dict[str, Dict] = {}

        for event in batch:
            if event["type"] == "vehicle":
                # 0.005° grid ≈ 500 m
                gk = f"{round(event['lat'], 3)}_{round(event['lon'], 3)}"
                cell = temp_traffic.setdefault(gk, {
                    "count": 0, "total_speed": 0.0,
                    "lat": round(event["lat"], 3),
                    "lon": round(event["lon"], 3),
                    "neighborhood": event["neighborhood"],
                })
                cell["count"] += 1
                cell["total_speed"] += event["speed"]

            elif event["type"] == "incident":
                with self._lock:
                    self.latest_events.insert(0, event)
                    self.latest_events = self.latest_events[:25]

        with self._lock:
            self.latest_traffic_data = temp_traffic

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------

    def get_traffic_density(self) -> List[Dict]:
        """Return congested grid cells (avg_speed < 35 mph, count >= 1)."""
        hotspots = []
        with self._lock:
            for data in self.latest_traffic_data.values():
                if data["count"] < 1:
                    continue
                avg_speed = data["total_speed"] / data["count"]
                if avg_speed < 35 and data["count"] >= 1:
                    hotspots.append({
                        "lat": data["lat"],
                        "lon": data["lon"],
                        "intensity": min(data["count"], 20),
                        "avg_speed": round(avg_speed, 1),
                        "neighborhood": data.get("neighborhood", ""),
                    })
        return hotspots

    def get_all_traffic(self) -> List[Dict]:
        """Return all grid cells (for heatmap)."""
        cells = []
        with self._lock:
            for data in self.latest_traffic_data.values():
                if data["count"] < 1:
                    continue
                avg_speed = data["total_speed"] / data["count"]
                cells.append({
                    "lat": data["lat"],
                    "lon": data["lon"],
                    "count": data["count"],
                    "avg_speed": round(avg_speed, 1),
                    "neighborhood": data.get("neighborhood", ""),
                })
        return cells

    def get_recent_events(self) -> List[Dict]:
        with self._lock:
            return list(self.latest_events[:10])

    def get_neighborhood_summary(self) -> List[Dict]:
        """Aggregate traffic status per neighborhood."""
        nb_stats: Dict[str, Dict] = {}
        with self._lock:
            for data in self.latest_traffic_data.values():
                nb = data.get("neighborhood", "Unknown")
                s = nb_stats.setdefault(nb, {"total_speed": 0.0, "count": 0, "cells": 0})
                s["total_speed"] += data["total_speed"]
                s["count"] += data["count"]
                s["cells"] += 1

        result = []
        for nb, s in nb_stats.items():
            if s["count"] == 0:
                continue
            avg = s["total_speed"] / s["count"]
            if avg < 10:
                status = "severe"
            elif avg < 20:
                status = "heavy"
            elif avg < 35:
                status = "moderate"
            else:
                status = "clear"
            result.append({"neighborhood": nb, "avg_speed": round(avg, 1), "status": status})

        return sorted(result, key=lambda x: x["avg_speed"])


processor = StreamProcessor()
