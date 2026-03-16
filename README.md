# Urban Pulse — Boston AI Intelligence Layer

Real-time AI spatial agent for Boston, MA. Combines LangGraph, live traffic,
and weather data to answer natural language queries and visualize results on
an interactive map.

## Concept

Ask questions like _"If it rains, where are the delays?"_ and get:
- AI-generated analysis of affected neighborhoods
- Live traffic and weather data overlaid on a Boston map
- Flood-risk zones and transit chokepoints highlighted

## Stack

- **Backend**: Python, FastAPI, LangGraph, Google Gemini
- **Frontend**: MapLibre GL JS, CartoDB dark tiles (no token required)
- **Data**: TomTom Traffic API, OpenWeatherMap
