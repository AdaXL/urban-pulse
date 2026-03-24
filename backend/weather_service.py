"""
Weather service — fetches real data from OpenWeatherMap when OPENWEATHER_API_KEY is set,
otherwise falls back to a season-aware simulation for Boston, MA.
"""
import os
import random
import asyncio
from datetime import datetime
from typing import Dict

import httpx

OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY")
BOSTON_LAT = 42.3601
BOSTON_LON = -71.0589

# Conditions that cause urban flooding / mobility problems
FLOOD_CONDITIONS = {"Rain", "Drizzle", "Thunderstorm", "Snow"}


async def get_current_weather(lat: float = BOSTON_LAT, lon: float = BOSTON_LON) -> Dict:
    """Return current weather dict.  'source' key is 'live' or 'simulated'."""
    if OPENWEATHER_API_KEY:
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    "https://api.openweathermap.org/data/2.5/weather",
                    params={
                        "lat": lat,
                        "lon": lon,
                        "appid": OPENWEATHER_API_KEY,
                        "units": "imperial",
                    },
                )
                resp.raise_for_status()
                d = resp.json()
                main_cond = d["weather"][0]["main"]
                return {
                    "condition": main_cond,
                    "description": d["weather"][0]["description"].capitalize(),
                    "temp_f": round(d["main"]["temp"]),
                    "feels_like_f": round(d["main"]["feels_like"]),
                    "humidity": d["main"]["humidity"],
                    "wind_speed_mph": round(d["wind"]["speed"]),
                    "is_raining": main_cond in FLOOD_CONDITIONS,
                    "source": "live",
                    "icon": d["weather"][0]["icon"],
                }
        except Exception as exc:
            print(f"[WeatherService] OpenWeatherMap error: {exc} — falling back to simulation")

    return _simulate_weather()


def _simulate_weather() -> Dict:
    """Season-aware Boston weather simulation."""
    month = datetime.now().month
    # 3-hour slot seed for consistency within the slot
    slot = (datetime.now().day * 8 + datetime.now().hour // 3)

    # (condition, description, base_temp_f, is_raining)
    if month in (12, 1, 2):
        pool = [
            ("Snow", "Light snow", 29, True),
            ("Clouds", "Overcast skies", 33, False),
            ("Clear", "Clear and cold", 28, False),
            ("Rain", "Freezing rain", 35, True),
        ]
    elif month in (3, 4, 5):
        pool = [
            ("Rain", "Moderate rain", 51, True),
            ("Drizzle", "Light drizzle", 50, True),
            ("Clouds", "Partly cloudy", 58, False),
            ("Clear", "Clear sky", 63, False),
        ]
    elif month in (6, 7, 8):
        pool = [
            ("Clear", "Sunny", 79, False),
            ("Clouds", "Partly cloudy", 75, False),
            ("Thunderstorm", "Afternoon thunderstorm", 72, True),
            ("Rain", "Light rain", 70, True),
        ]
    else:  # Sep-Nov
        pool = [
            ("Clouds", "Overcast", 57, False),
            ("Rain", "Steady rain", 53, True),
            ("Clear", "Clear and crisp", 61, False),
            ("Fog", "Dense fog", 48, False),
        ]

    cond, desc, base_temp, is_raining = pool[slot % len(pool)]
    temp = base_temp + random.randint(-2, 3)

    return {
        "condition": cond,
        "description": desc,
        "temp_f": temp,
        "feels_like_f": temp - random.randint(0, 5),
        "humidity": random.randint(55, 88),
        "wind_speed_mph": random.randint(5, 22),
        "is_raining": is_raining,
        "source": "simulated",
        "icon": _icon_for(cond),
    }


def _icon_for(condition: str) -> str:
    return {
        "Clear": "01d",
        "Clouds": "03d",
        "Rain": "10d",
        "Drizzle": "09d",
        "Thunderstorm": "11d",
        "Snow": "13d",
        "Fog": "50d",
    }.get(condition, "03d")
