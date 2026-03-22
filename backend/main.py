"""
Urban Pulse — FastAPI backend

Endpoints:
  GET  /                  health check + mode info
  GET  /health            same, JSON
  GET  /api/weather       current weather
  GET  /api/traffic       current traffic hotspots + neighborhood summary
  GET  /api/events        recent incidents
  POST /api/query         run the LangGraph agent
  WS   /ws/stream         real-time push: traffic + events every 5 s

Traffic data source priority:
  1. TomTom API  (when TOMTOM_API_KEY is set) — real speeds + real incidents
  2. StreamProcessor simulation               — time-of-day Boston model
"""
import asyncio
import os
from typing import List, Optional

from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.agent import agent_app
from backend.stream_processor import processor
from backend.weather_service import get_current_weather
import backend.traffic_service as ts

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Urban Pulse API",
    description="Real-time AI spatial agent for Boston urban intelligence",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

@app.on_event("startup")
async def startup():
    processor.start()
    gemini  = "✓ Gemini LLM"       if os.getenv("GOOGLE_API_KEY")       else "✗ Gemini (demo mode)"
    weather = "✓ OpenWeatherMap"   if os.getenv("OPENWEATHER_API_KEY")  else "✗ Weather (simulated)"
    traffic = f"✓ TomTom Traffic (cache {ts.CACHE_TTL}s)" if ts.is_available() else "✗ Traffic (simulated)"
    print(f"\n🌆 Urban Pulse API ready\n   {gemini}\n   {weather}\n   {traffic}\n")


@app.on_event("shutdown")
async def shutdown():
    processor.stop()


# ---------------------------------------------------------------------------
# Helpers — unified traffic + events (live or simulated)
# ---------------------------------------------------------------------------

async def _get_hotspots_and_summary():
    """Return (hotspots, nb_summary, source)."""
    live_hotspots = await ts.get_traffic_hotspots()
    live_summary  = await ts.get_neighborhood_summary()

    if live_hotspots is not None and live_summary is not None:
        return live_hotspots, live_summary, "live"

    return (
        processor.get_traffic_density(),
        processor.get_neighborhood_summary(),
        "simulated",
    )


async def _get_events():
    """Return (events, source)."""
    live = await ts.get_incidents()
    if live is not None:
        return live, "live"
    return processor.get_recent_events(), "simulated"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class QueryRequest(BaseModel):
    query: str
    center_lat: Optional[float] = 42.3601
    center_lon: Optional[float] = -71.0589


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------

@app.get("/")
@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "Urban Pulse API",
        "version": "2.0.0",
        "modes": {
            "llm":     "live" if os.getenv("GOOGLE_API_KEY")      else "simulated",
            "weather": "live" if os.getenv("OPENWEATHER_API_KEY") else "simulated",
            "traffic": "live" if ts.is_available()                else "simulated",
        },
    }


@app.get("/api/weather")
async def weather_endpoint():
    return await get_current_weather()


@app.get("/api/traffic")
async def traffic_endpoint():
    hotspots, nb_summary, source = await _get_hotspots_and_summary()
    return {
        "hotspots":            hotspots,
        "neighborhood_summary": nb_summary,
        "source":              source,
    }


@app.get("/api/events")
async def events_endpoint():
    events, source = await _get_events()
    return {"events": events, "source": source}


@app.post("/api/query")
async def query_agent(req: QueryRequest):
    initial_state = {
        "query":              req.query,
        "intent":             "",
        "weather":            {},
        "traffic_hotspots":   [],
        "all_traffic":        [],
        "neighborhood_summary": [],
        "recent_events":      [],
        "impacted_areas":     [],
        "chokepoints":        [],
        "layers":             [],
        "final_response":     "",
    }
    result = await agent_app.ainvoke(initial_state)
    return {
        "response":            result["final_response"],
        "intent":              result["intent"],
        "layers":              result["layers"],
        "weather":             result["weather"],
        "neighborhood_summary": result["neighborhood_summary"],
    }


# ---------------------------------------------------------------------------
# WebSocket streaming
# ---------------------------------------------------------------------------

class _ConnMgr:
    def __init__(self):
        self._clients: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self._clients.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self._clients:
            self._clients.remove(ws)


_mgr = _ConnMgr()


@app.websocket("/ws/stream")
async def ws_stream(websocket: WebSocket):
    await _mgr.connect(websocket)
    tick = 0
    try:
        while True:
            # ── Traffic (every 5 s) ─────────────────────────────────────
            hotspots, nb_summary, t_source = await _get_hotspots_and_summary()
            await websocket.send_json({
                "type":                "traffic",
                "hotspots":            hotspots,
                "neighborhood_summary": nb_summary,
                "source":              t_source,
            })

            # ── Events (every 5 s) ──────────────────────────────────────
            events, e_source = await _get_events()
            if events:
                await websocket.send_json({
                    "type":   "events",
                    "events": events,
                    "source": e_source,
                })

            # ── Weather (every 60 s) ────────────────────────────────────
            if tick % 12 == 0:
                weather = await get_current_weather()
                await websocket.send_json({"type": "weather", "weather": weather})

            tick += 1
            await asyncio.sleep(5)

    except WebSocketDisconnect:
        _mgr.disconnect(websocket)
    except Exception:
        _mgr.disconnect(websocket)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=True)
