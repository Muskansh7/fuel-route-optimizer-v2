# Fuel Route Planner API (v2)

A Django REST API that takes a start and finish location in the USA and returns:

- the driving route (GeoJSON line + a ready-to-open interactive map),
- the **cheapest fuel stops** along the way for a vehicle with a **500-mile range**,
- the **total fuel cost** at **10 miles per gallon**.

Built with **Django 6.1.4** and Django REST Framework. Routing uses the free, keyless
[OSRM](https://project-osrm.org/) API, and each new trip makes **one routing call**.

**Live demo:** https://fuel-route-optimizer-qcyv.onrender.com (Render free tier: the first request after 15 idle minutes takes ~30–50 s to wake up).

- `/` demo frontend (map, price-sign totals, stop list, raw API response)
- `/api/route/?start=New York, NY&finish=Los Angeles, CA` JSON API
- `/healthz/` health check

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.12+
pip install -r requirements.txt
python manage.py migrate
python manage.py load_fuel_stations                   # ~3 s, fully offline
python manage.py runserver
```

Then open the demo frontend at `http://127.0.0.1:8000/`, or call the API:

```
GET http://127.0.0.1:8000/api/route/?start=New York, NY&finish=Los Angeles, CA
```

A simpler server-rendered map is also at `/api/route/map/?start=...&finish=...`.

Run the tests (no network needed, the routing API is mocked):

```bash
python manage.py test routing
```

---

## API

### `GET /api/route/` or `POST /api/route/`

| Parameter            | Required | Description |
|----------------------|----------|-------------|
| `start`, `finish`    | yes      | `"City, ST"`, `"City, State"`, a ZIP code, `"lat,lon"`, or any US address |
| `start_fuel_gallons` | no       | Fuel in the tank at departure, 0–50. **Default: full tank (50 gal)** |
| `stop_penalty`       | no       | Dollars a stop must save to be worth making. **Default 10.** `0` returns the pure cheapest plan (which can include 2-gallon top-ups) |
| `corridor_miles`     | no       | How far a station may be from the route. Default 5, widening to 10/20/35 automatically if a stretch has no stations |
| `output`             | no       | `json` (default) or `geojson` (a FeatureCollection you can paste into geojson.io) |

POST takes the same fields as a JSON body.

**Response (abridged, illustrative values)**

```json
{
  "start":  {"label": "New York, NY", "latitude": 40.75, "longitude": -73.99, "resolved_by": "gazetteer"},
  "finish": {"label": "Los Angeles, CA", "...": "..."},
  "route": {
    "distance_miles": 2789.4,
    "duration_hours": 41.2,
    "geometry": {"type": "LineString", "coordinates": [[-73.99, 40.75], "..."]}
  },
  "fuel_stops": [
    {
      "stop_number": 1, "name": "QUIKTRIP #605", "city": "Saint Louis", "state": "MO",
      "price_per_gallon": 2.899, "route_mile": 893.8, "distance_from_route_miles": 0.0,
      "gallons_purchased": 45.89, "cost": 133.04, "latitude": 38.63, "longitude": -90.24
    }
  ],
  "summary": {
    "total_fuel_cost": 617.85,
    "total_gallons_purchased": 208.09,
    "number_of_fuel_stops": 8,
    "trip_fuel_used_gallons": 258.09,
    "starting_fuel_gallons": 50.0,
    "fuel_left_at_arrival_gallons": 0.0,
    "average_price_paid": 2.969
  },
  "map_url": "http://127.0.0.1:8000/api/route/map/?start=...&finish=...",
  "meta": {"routing_api_calls": 1, "geocoding_api_calls": 0, "route_cache_hit": false,
           "plan_cache_hit": false, "routing_ms": 610.4, "planning_ms": 180.2, "compute_ms": 791.0}
}
```

Errors return `{"error": "..."}` with `400` (bad input or location outside the USA),
`422` (no road route, e.g. Hawaii, or a stretch longer than 500 miles with no listed station),
`429` (rate limit, 60/min per IP), or `502` (routing service down).

### `GET /api/route/map/`

Same parameters. Returns an HTML page (Leaflet + OpenStreetMap tiles) with the route,
numbered fuel stops and a cost breakdown. It reuses the cached route, so opening the
map costs no extra routing call.

---

## How it works

```
request ─► geocode start/finish ─► OSRM (1 call, cached) ─► project stations onto route ─► greedy optimiser ─► JSON / map
            (offline, 0 calls)                              (KD-tree, numpy)               (provably optimal)
```

**1. Station data, loaded once.** `load_fuel_stations` reads the CSV, drops the 620 Canadian rows,
merges duplicate OPIS IDs (keeping the cheapest price), and geocodes each station
**offline** to its town using the US ZIP gazetteer from the `zipcodes` package.
All 6,626 US stations are matched. No geocoding API is needed, at load time or per request.

**2. Few external calls.** `"City, ST"`, ZIP codes and `"lat,lon"` are resolved from the same
offline gazetteer, so a normal request makes **one** HTTP call (OSRM). Only free-form
addresses are looked up online: Nominatim, falling back to Photon (both OpenStreetMap, no key)
because Nominatim refuses many shared cloud IPs. The route geometry is requested as compact
`polyline6` (~0.3 MB instead of ~1.5 MB of GeoJSON coast to coast) and decoded with numpy. Routes are cached for 24 h, so
repeated trips make **zero** calls. `meta` reports the call count on every response.

**3. Finding stations on the route.** The OSRM polyline is densified to 0.5-mile spacing
and put into a `scipy` KD-tree (3-D unit vectors, so distances are accurate on a sphere).
All stations near the route's bounding box are queried in one vectorised call, giving each
station its **mile marker** along the route and its **distance from the route**.

**4. Choosing stops.** This is the classic *gas station problem*. At each station:
- if a **cheaper** station is within 500 miles → buy just enough fuel to reach it;
- else if the **destination** is within 500 miles → buy just enough to finish;
- else → **fill up** and go to the cheapest station within reach.

This greedy is optimal for a fixed route. `test_optimizer.py` checks it against an exact
dynamic-programming solver on 300 random instances.

**Fewer, sensible stops.** On real routes the pure cheapest plan makes silly stops
(0.03 gal in St. Peters MO, 1.4 gal in Lexington NE) to save cents. So by default every
stop also "costs" `$10` (`stop_penalty`) and the planner minimises
*fuel dollars + $10 × stops* **exactly**, using the structure from Khuller, Malekian &
Mestre, *To Fill or Not to Fill* (2011): between consecutive stops you either fill up
(if the next stop is dearer) or buy just enough to arrive empty. That leaves a small
set of fuel-on-arrival states per station, solved by a numpy-vectorised DP in ~10 ms.
It is checked against a brute-force solver on 400 random instances.
The response reports `cheapest_possible_fuel_cost` next to the plan's cost, so the
trade-off is visible; `stop_penalty=0` gives the strictly cheapest plan.

**Performance.** Real OSRM routes carry 60k+ vertices coast to coast. The geometry is fetched
as `polyline6` (~5x smaller than GeoJSON), decoded with numpy, and thinned to one vertex per
quarter mile (along-road mileage preserved). Prepared routes stay in memory and whole plans are
cached for 24 h. Measured on the live Render free instance (0.1 CPU), Dec 2026:

| Request | End to end | Breakdown (`meta`) |
|---|---|---|
| New York → Los Angeles, first time | ~2.7 s | ~1.2 s waiting for OSRM, ~0.6 s planning |
| Same trip again | ~0.3 s | 0 API calls, plan served from cache |
| Same route, different options | ~0.5 s | 0 API calls, ~0.1 s planning |
| Chicago → Houston, first time | ~1.4 s | ~1.0 s OSRM, ~0.1 s planning |

On a laptop the planning step for a cross-country trip is ~50 ms; the rest is the free router.

---

## Assumptions and trade-offs

- **Vehicle starts with a full tank** (500 miles of fuel) and `total_fuel_cost` is what is
  spent at stops on the way. Pass `start_fuel_gallons=0..50` to change this. The summary also
  reports total gallons burned for the whole trip.
- **Stations are located at town level.** The CSV has highway/exit addresses with no coordinates,
  so each station sits at its town's centroid. That is why the 5-mile corridor exists, and
  `distance_from_route_miles` is approximate.
- **Small detours are ignored** when comparing prices (stations are within a few miles of the road).
- **Stops vs. cents.** The default `$10` stop penalty trades a few cents for fewer stops; pass
  `stop_penalty=0` for the strictly cheapest plan.
- **Alaska/Hawaii.** The price list has no Alaska or Hawaii stations (and Canadian rows are dropped),
  so those trips return a clear `422`.
- **OSRM demo server** is fine for an assessment but not for production traffic. Set
  `OSRM_BASE_URL` to a self-hosted OSRM (or swap the client in `routing_client.py`).
- The cache is in-process (`LocMemCache`). Use Redis in production so workers share it.

## Project layout

```
config/                    Django settings & root URLs
routing/
  models.py                FuelStation
  management/commands/     load_fuel_stations (CSV → DB, offline geocoding)
  services/
    geocoding.py           offline gazetteer + Nominatim fallback
    routing_client.py      OSRM client (1 call, cached)
    geometry.py            route mileage, KD-tree projection, simplification
    station_index.py       in-memory numpy station arrays
    fuel_optimizer.py      greedy optimal refuelling
    planner.py             orchestration + response shape
  views.py / serializers.py / urls.py
  templates/routing/index.html  demo frontend (static/routing/app.js, app.css)
  templates/routing/map.html    simple server-rendered Leaflet map
  tests/                   optimiser proof-by-DP, API tests with mocked OSRM
data/fuel-prices.csv       supplied price file
postman_collection.json    ready-made requests for the demo
```

## Deployment (Render)

`render.yaml` describes the service. `build.sh` installs dependencies, collects static files,
creates the SQLite database and loads the stations at build time, so the running app only reads.
It runs gunicorn with one worker and four threads, so the in-memory route cache is shared.

1. Render dashboard → **New → Blueprint** → pick this repo (or **New → Web Service** with
   build command `./build.sh` and start command from `render.yaml`).
2. Set `DJANGO_SECRET_KEY` (the blueprint generates one), `DJANGO_DEBUG=false`, `PYTHON_VERSION=3.13.5`.

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `OSRM_BASE_URL` | `https://router.project-osrm.org` |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org/search` |
| `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS` | dev defaults |
| `API_RATE_LIMIT` | `60/min` |

Map data and tiles © OpenStreetMap contributors. Routing by OSRM. Geocoding fallback by Nominatim/Photon.
Seven-segment font: DSEG by Keshikan (SIL OFL 1.1).
