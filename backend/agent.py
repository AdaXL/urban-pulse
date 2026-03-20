"""
LangGraph agent for Urban Pulse.

Flow:
  analyze → collect_data → spatial_reasoning → generate_response

- analyze:           LLM intent classification (falls back to keyword matching)
- collect_data:      parallel fetch of weather + traffic + events
- spatial_reasoning: build GeoJSON layers from data + intent
- generate_response: LLM narrative response (falls back to template)
"""
import os
import asyncio
from typing import Dict, List, TypedDict, Optional

from langgraph.graph import StateGraph, END
from langchain_core.messages import HumanMessage, SystemMessage

from backend.weather_service import get_current_weather
from backend.stream_processor import processor
import backend.traffic_service as ts
from backend.spatial_tools import (
    NEIGHBORHOODS,
    find_impacted_areas,
    get_affected_chokepoints,
)

# ---------------------------------------------------------------------------
# Optional LLM (Gemini 1.5 Flash)
# ---------------------------------------------------------------------------

_llm = None
try:
    if os.getenv("GOOGLE_API_KEY"):
        from langchain_google_genai import ChatGoogleGenerativeAI
        _llm = ChatGoogleGenerativeAI(
            model="gemini-2.0-flash",
            temperature=0.3,
            max_retries=0,   # fail fast → keyword fallback, no 43 s quota wait
        )
        print("[Agent] Gemini 2.0 Flash loaded.")
    else:
        print("[Agent] GOOGLE_API_KEY not set — using keyword fallback.")
except Exception as exc:
    print(f"[Agent] LLM init failed: {exc} — using keyword fallback.")


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class AgentState(TypedDict):
    query: str
    intent: str                      # weather_impact | traffic | events | general
    weather: Dict
    traffic_hotspots: List[Dict]
    all_traffic: List[Dict]
    neighborhood_summary: List[Dict]
    recent_events: List[Dict]
    impacted_areas: List[Dict]
    chokepoints: List[Dict]
    layers: List[Dict]
    final_response: str


# ---------------------------------------------------------------------------
# Node 1 — analyze intent
# ---------------------------------------------------------------------------

async def analyze(state: AgentState) -> Dict:
    query = state["query"].lower()

    if _llm:
        try:
            msgs = [
                SystemMessage(content=(
                    "Classify the user query into EXACTLY one of these labels "
                    "(respond with just the label, nothing else):\n"
                    "  weather_impact  — weather effects on traffic / transit\n"
                    "  traffic         — current traffic conditions\n"
                    "  events          — incidents, accidents, road closures\n"
                    "  general         — anything else about the city\n"
                )),
                HumanMessage(content=state["query"]),
            ]
            resp = await _llm.ainvoke(msgs)
            intent = resp.content.strip().lower().split()[0]
            if intent not in ("weather_impact", "traffic", "events", "general"):
                intent = "general"
            return {"intent": intent}
        except Exception as exc:
            print(f"[Agent] LLM classify error: {exc}")

    # Keyword fallback
    if any(w in query for w in ("rain", "weather", "flood", "storm", "snow", "wet")):
        return {"intent": "weather_impact"}
    if any(w in query for w in ("traffic", "congestion", "delay", "slow", "jam", "commute")):
        return {"intent": "traffic"}
    if any(w in query for w in ("accident", "incident", "closure", "crash", "event")):
        return {"intent": "events"}
    return {"intent": "general"}


# ---------------------------------------------------------------------------
# Node 2 — collect data
# ---------------------------------------------------------------------------

async def collect_data(state: AgentState) -> Dict:
    # Fetch weather + all traffic sources concurrently
    weather, live_hotspots, live_summary, live_events = await asyncio.gather(
        get_current_weather(),
        ts.get_traffic_hotspots(),    # None when no TomTom key
        ts.get_neighborhood_summary(),
        ts.get_incidents(),
    )

    # Fall back to simulation for any missing live data
    hotspots   = live_hotspots if live_hotspots  is not None else await asyncio.to_thread(processor.get_traffic_density)
    nb_summary = live_summary  if live_summary   is not None else await asyncio.to_thread(processor.get_neighborhood_summary)
    events     = live_events   if live_events    is not None else await asyncio.to_thread(processor.get_recent_events)
    all_traffic = await asyncio.to_thread(processor.get_all_traffic)  # always simulation (visual heatmap base)

    return {
        "weather":              weather,
        "traffic_hotspots":     hotspots,
        "all_traffic":          all_traffic,
        "neighborhood_summary": nb_summary,
        "recent_events":        events,
    }


# ---------------------------------------------------------------------------
# Node 3 — spatial reasoning + layer building
# ---------------------------------------------------------------------------

def _make_traffic_layer(hotspots: List[Dict]) -> Dict:
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [h["lon"], h["lat"]]},
            "properties": {
                "intensity": h["intensity"],
                "avg_speed": h["avg_speed"],
                "neighborhood": h.get("neighborhood", ""),
            },
        }
        for h in hotspots
    ]
    return {
        "id": "traffic-hotspots",
        "label": "Traffic Congestion",
        "type": "circle",
        "data": {"type": "FeatureCollection", "features": features},
    }


def _make_weather_layer(areas: List[Dict]) -> Dict:
    risk_colors = {"critical": "#ff2244", "elevated": "#ff8800", "minor": "#ffcc00"}
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [a["polygon"]]},
            "properties": {
                "name": a["name"],
                "risk_level": a["risk_level"],
                "color": risk_colors.get(a["risk_level"], "#0066ff"),
            },
        }
        for a in areas
    ]
    return {
        "id": "weather-impact",
        "label": "Weather Impact Zones",
        "type": "fill",
        "data": {"type": "FeatureCollection", "features": features},
    }


def _make_chokepoint_layer(chokepoints: List[Dict]) -> Dict:
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [cp["lon"], cp["lat"]]},
            "properties": {"name": cp["name"], "flood_sensitive": cp["flood_sensitive"]},
        }
        for cp in chokepoints
    ]
    return {
        "id": "chokepoints",
        "label": "Transit Chokepoints",
        "type": "symbol",
        "data": {"type": "FeatureCollection", "features": features},
    }


def _make_events_layer(events: List[Dict]) -> Dict:
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [ev["lon"], ev["lat"]]},
            "properties": {"text": ev["text"], "timestamp": ev.get("timestamp", "")},
        }
        for ev in events
        if "lat" in ev and "lon" in ev
    ]
    return {
        "id": "incidents",
        "label": "Live Incidents",
        "type": "incident",
        "data": {"type": "FeatureCollection", "features": features},
    }


async def spatial_reasoning(state: AgentState) -> Dict:
    intent = state["intent"]
    weather = state["weather"]
    layers = []
    impacted_areas: List[Dict] = []
    chokepoints: List[Dict] = []

    # Always include traffic layer
    if state["traffic_hotspots"]:
        layers.append(_make_traffic_layer(state["traffic_hotspots"]))

    if intent == "weather_impact":
        # For weather-impact queries ("if it rains…"), always model rain scenario
        # regardless of current weather so the user sees the relevant impact zones.
        query_lower = state.get("query", "").lower()
        cond = "Rain"
        if any(w in query_lower for w in ("snow", "blizzard", "ice")):
            cond = "Snow"
        elif weather.get("is_raining"):
            cond = weather.get("condition", "Rain")

        impacted_areas = find_impacted_areas(cond)
        chokepoints = get_affected_chokepoints(cond)
        if impacted_areas:
            layers.append(_make_weather_layer(impacted_areas))
        if chokepoints:
            layers.append(_make_chokepoint_layer(chokepoints))

    elif weather.get("is_raining") and intent in ("general",):
        cond = weather.get("condition", "Rain")
        impacted_areas = find_impacted_areas(cond)
        chokepoints = get_affected_chokepoints(cond)
        if impacted_areas:
            layers.append(_make_weather_layer(impacted_areas))
        if chokepoints:
            layers.append(_make_chokepoint_layer(chokepoints))

    if intent == "events" and state["recent_events"]:
        layers.append(_make_events_layer(state["recent_events"]))

    return {
        "layers": layers,
        "impacted_areas": impacted_areas,
        "chokepoints": chokepoints,
    }


# ---------------------------------------------------------------------------
# Node 4 — generate response
# ---------------------------------------------------------------------------

async def generate_response(state: AgentState) -> Dict:
    weather = state["weather"]
    nb_summary = state["neighborhood_summary"]
    impacted = state["impacted_areas"]
    hotspots = state["traffic_hotspots"]
    events = state["recent_events"]
    intent = state["intent"]

    # Build context for LLM / template
    worst_traffic = nb_summary[:3] if nb_summary else []
    worst_str = ", ".join(
        f"{n['neighborhood']} ({n['status']}, {n['avg_speed']} mph)" for n in worst_traffic
    ) if worst_traffic else "no significant congestion detected"

    high_risk = [a["name"] for a in impacted if a.get("risk_level") in ("critical", "elevated")]
    flood_str = ", ".join(high_risk) if high_risk else "no high-risk zones identified"

    recent_event_str = events[0]["text"] if events else "no recent incidents"
    weather_str = f"{weather['description']}, {weather['temp_f']}°F, wind {weather['wind_speed_mph']} mph"

    if _llm:
        try:
            context = (
                f"Current Boston conditions — "
                f"Weather: {weather_str}. "
                f"Top congested areas: {worst_str}. "
                f"Flood/weather risk zones: {flood_str}. "
                f"Latest incident: {recent_event_str}."
            )
            msgs = [
                SystemMessage(content=(
                    "You are Urban Pulse, a real-time AI assistant monitoring Boston, MA. "
                    "Answer the user's query in 2-4 sentences using the provided city data. "
                    "Be specific about neighborhoods, give practical advice, and sound authoritative. "
                    "Do not mention that data is simulated."
                )),
                HumanMessage(content=f"Context: {context}\n\nUser query: {state['query']}"),
            ]
            resp = await _llm.ainvoke(msgs)
            return {"final_response": resp.content.strip()}
        except Exception as exc:
            print(f"[Agent] LLM response error: {exc}")

    # Template fallback
    if intent == "weather_impact":
        query_lower = state.get("query", "").lower()
        is_hypothetical = any(w in query_lower for w in ("if", "would", "should", "when it"))
        if weather.get("is_raining"):
            resp = (
                f"⚠️ Active {weather['condition'].lower()}: {weather_str}. "
                f"High-risk flood zones: {flood_str}. "
                f"Worst congestion: {worst_str}. "
                f"Allow extra time around the Seaport tunnels and Back Bay — these areas are flood-prone."
            )
        elif is_hypothetical or high_risk:
            resp = (
                f"🌧 Rain impact analysis: If heavy rain hits Boston, the highest-risk areas are "
                f"{flood_str} — all built on low-elevation or landfill. "
                f"These zones are highlighted on the map. "
                f"Current traffic (pre-rain): {worst_str}. "
                f"Key bottlenecks to watch: Callahan/Sumner tunnels and South Station."
            )
        else:
            resp = (
                f"Current weather: {weather_str}. "
                f"No active precipitation — traffic is {worst_str}. "
                f"Boston's flood-prone zones (Seaport, Back Bay, East Boston) are marked on the map for reference."
            )
    elif intent == "traffic":
        if hotspots:
            resp = (
                f"🚦 {len(hotspots)} congestion hotspot(s) detected. "
                f"Slowest areas: {worst_str}. "
                f"Latest incident: {recent_event_str}."
            )
        else:
            resp = f"Roads are moving well across Boston. Weather: {weather_str}."
    elif intent == "events":
        if events:
            resp = (
                f"📡 {len(events)} recent incident(s) detected. "
                + " | ".join(e["text"] for e in events[:3])
            )
        else:
            resp = "No significant incidents reported in the last few minutes."
    else:
        resp = (
            f"Urban Pulse — Boston, MA. "
            f"Weather: {weather_str}. "
            f"Traffic summary: {worst_str}. "
            f"Latest event: {recent_event_str}."
        )

    return {"final_response": resp}


# ---------------------------------------------------------------------------
# Build graph
# ---------------------------------------------------------------------------

workflow = StateGraph(AgentState)
workflow.add_node("analyze", analyze)
workflow.add_node("collect_data", collect_data)
workflow.add_node("spatial_reasoning", spatial_reasoning)
workflow.add_node("generate_response", generate_response)

workflow.set_entry_point("analyze")
workflow.add_edge("analyze", "collect_data")
workflow.add_edge("collect_data", "spatial_reasoning")
workflow.add_edge("spatial_reasoning", "generate_response")
workflow.add_edge("generate_response", END)

agent_app = workflow.compile()
