# US Route Fuel Optimizer

Django + DRF API that takes a US start and finish location, draws the driving
route, and returns the **cost-optimal fuel stops** for a vehicle with a
**500-mile range at 10 mpg**, using the supplied OPIS truck-stop price CSV.

- Interactive Leaflet map (keyless Esri World Street Map basemap, fully
  configurable)
- Free, keyless routing via the public OSRM demo server
- One routing request per unique trip, then served from a Redis cache
- One-command Docker Compose stack (Django + PostGIS + Redis)

## Run with Docker

Prerequisites: Docker 29+ with Compose (Docker Desktop on Windows or macOS).

```powershell
docker compose up --build
```

Open <http://127.0.0.1:8000/>. Compose starts:

| Service | Image | Purpose |
| --- | --- | --- |
| `web` | built from `Dockerfile` | Gunicorn + WhiteNoise, port 8000 |
| `db` | `postgis/postgis:17-3.7` | stations + geocode cache |
| `redis` | `redis:7-alpine` | route plans, with AOF persistence |

On startup the `web` container waits for PostgreSQL and Redis, applies
migrations, imports `data/stations_us.csv.gz` (an idempotent upsert, so it is
safe on every boot), and then runs Gunicorn. Static files are collected during
the image build and served by WhiteNoise, so no separate web server is needed.
OSRM, Nominatim and map tiles are still external internet services.

Compose deliberately overrides `DB_HOST` and `REDIS_URL` with the service names,
so the `127.0.0.1` values in a local `.env` never leak into containers. Other
settings can be overridden with environment variables or the existing `.env`
file, for example:

```powershell
$env:DJANGO_SECRET_KEY = "replace-me"
$env:DJANGO_ALLOWED_HOSTS = "localhost,127.0.0.1,demo.example.com"
$env:DJANGO_CSRF_TRUSTED_ORIGINS = "https://demo.example.com"
docker compose up --build -d
```

Volumes:

- `pgdata` keeps PostgreSQL data across `docker compose down` / `up`.
- `redisdata` keeps the Redis AOF, so stored plan URLs survive restarts and
  redeploys. `docker compose down -v` wipes both volumes and forces a clean
  bootstrap.

Useful commands:

```powershell
docker compose logs -f web
docker compose exec web python manage.py check
docker compose exec web python -m pytest
docker compose exec redis redis-cli keys 'route:*'
docker compose down      # stop containers, keep volumes
docker compose down -v   # stop and delete database + Redis data
```

The image includes the test dependencies, so `pytest` can run inside the `web`
container. The PostgreSQL role created by the image is a superuser, which lets
the tests create their PostGIS test database.

## Run locally

Prerequisites: Python 3.15+, PostgreSQL 19 with the **PostGIS** extension, and
Redis 7+ (or a compatible server such as Memurai). All running locally.

Redis is used only for computed route plans. The defaults assume it listens at
`redis://127.0.0.1:6379/0`; override `REDIS_URL` in `.env` if needed. On WSL:

```powershell
wsl -e sh -lc "sudo service redis-server start"
```

Then confirm it answers with `wsl redis-cli ping` (or `redis-cli ping` on a
native install).

```powershell
# 1. Create the database role and database, then enable PostGIS (run once)
psql -U postgres -c "CREATE ROLE route_optimizer WITH LOGIN PASSWORD 'route_optimizer' CREATEDB;"
psql -U postgres -c "ALTER ROLE route_optimizer SUPERUSER;"  # local dev only
psql -U postgres -c "CREATE DATABASE route_optimizer OWNER route_optimizer;"
psql -U postgres -d route_optimizer -c "CREATE EXTENSION IF NOT EXISTS postgis;"

# 2. Install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Configure environment
Copy-Item .env.example .env   # edit if your PostgreSQL credentials differ

# 4. Create tables and load the pre-geocoded station fixture
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py import_stations

# 5. Run
.\.venv\Scripts\python.exe manage.py runserver
```

`CREATE EXTENSION` must be run by a PostgreSQL superuser (or a role with
privileges to install it). The migration also issues
`CREATE EXTENSION IF NOT EXISTS postgis`; the superuser grant above lets the
same migration enable PostGIS in the throw-away test database as well. On a
shared server, pre-create the extension instead and drop the `SUPERUSER`
grant.

Open <http://127.0.0.1:8000/> for the planner UI, or
<http://127.0.0.1:8000/api/docs/> for Swagger UI.

The station fixture (`data/stations_us.csv.gz`) and the offline place/ZIP
indexes are committed, so step 4 works without downloading anything.

## API

### `POST /api/v1/plan/`

```json
{
  "start": "Los Angeles, CA",
  "finish": "New York, NY",
  "corridor_miles": 10,
  "initial_fuel_price": 4.10
}
```

`start` and `finish` accept `"City, ST"`, a 5-digit ZIP, `"lat,lon"`, or
`{"lat": 34.05, "lon": -118.24}`. `corridor_miles` and `initial_fuel_price` are
optional. `"refresh": true` bypasses the stored plan.

Example with PowerShell:

```powershell
$body = '{"start":"Los Angeles, CA","finish":"New York, NY"}'
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/plan/ `
  -Method POST -ContentType application/json -Body $body
```

Abbreviated response:

```json
{
  "id": "0c7b20ce-...",
  "resolved": {
    "start": {"label": "Los Angeles", "latitude": 34.05223, "longitude": -118.24368},
    "finish": {"label": "New York City", "latitude": 40.71427, "longitude": -74.00597}
  },
  "route": {
    "distance_miles": 2793.4,
    "duration_hours": 49.86,
    "bbox": [-118.24357, 34.052218, -74.002529, 41.756696],
    "geometry": {"type": "LineString", "coordinates": [[-118.24, 34.05], "..."]},
    "map_url": "/api/v1/routes/0c7b20ce-.../map"
  },
  "fuel": {
    "stops": [
      {
        "sequence": 1,
        "station": {"name": "Maverik #674", "city": "North Las Vegas", "state": "NV",
                    "latitude": 36.19886, "longitude": -115.1175},
        "mile": 272.5,
        "price_per_gallon": 3.282,
        "gallons": 27.25,
        "cost": 89.45,
        "tank_after_gallons": 50.0,
        "range_after_miles": 500.0
      }
    ],
    "total_purchases_cost": 693.57,
    "total_purchases_gallons": 229.33,
    "fuel_consumed_gallons": 279.34,
    "leftover_gallons": 0.0,
    "estimated_origin_price_per_gallon": 3.954,
    "initial_tank_cost_estimate": 197.7,
    "total_cost_including_initial_estimate": 891.27
  },
  "meta": {"cache_hit": false, "processing_ms": 4324.0, "candidate_station_count": 206}
}
```

Responses:

| Status | Meaning |
| --- | --- |
| 200 | Plan returned (`X-Cache: HIT` or `MISS`) |
| 400 | Invalid request or a location outside the USA |
| 422 | No station coverage within the 500-mile range (response includes the gap) |
| 503 | OSRM, the station database, or the Redis plan store is unavailable |

A stored plan that has passed its 30-day TTL returns `410 plan_expired` for a
7-day grace period (configurable), then a plain `404`.

### Other endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Planner demo page |
| `POST` | `/api/v1/plan/` | Create/return a plan |
| `GET` | `/api/v1/routes/{id}/` | Fetch a stored plan as JSON |
| `GET` | `/api/v1/routes/{id}/map` | Full-screen Leaflet map for a stored plan |
| `GET` | `/api/v1/health/` | Station count, provider, vehicle settings |
| `GET` | `/api/schema/` | OpenAPI 3 schema |
| `GET` | `/api/docs/` | Swagger UI |

## How it works

1. **Resolve locations.** An offline GeoNames index (populated places + ZIPs,
   built from the free GeoNames dumps) resolves `"City, ST"` and ZIP queries.
   `lat,lon` is accepted directly. Nominatim is used only as a cached fallback
   for free-form addresses; results are stored in `GeocodeCache`.
2. **Route once.** A single OSRM `/route/v1/driving` request returns the full
   GeoJSON geometry, distance and duration. Transient failures get one retry.
   Identical start/finish/options requests are served from Redis for 30 days.
   Each plan is stored under `route:plan:{id}`, indexed by request hash at
   `route:req:{cache_key}`, with a small `route:meta:{id}` record that survives
   for another 7 days so expired links can explain themselves.
3. **Project stations onto the route.** Stations are stored in PostgreSQL as
   PostGIS `geography(Point, 4326)` values with a GiST index. One indexed query
   filters stations with `ST_DWithin` (default 10-mile corridor) and returns
   each one's geodesic detour plus its nearest-point fraction along a
   simplified route line. The fraction is mapped onto the full OSRM distance to
   produce the route mile. Stations within ~1 mile of each other are deduped to
   the cheapest. No stations are loaded into application memory.
4. **Optimize fuel purchases.** A greedy `O(n)` pass over the projected
   stations. At each stop: if a strictly cheaper station is reachable, buy just
   enough to reach it; otherwise fill the tank. The destination is inserted as
   a virtual station priced at zero so the final purchase never leaves
   unnecessary fuel behind. The result is the minimum possible fuel cost for
   the fixed route and is validated against an independent LP solver in the
   test suite.
5. **Render.** The API returns a simplified GeoJSON LineString (hard-capped at
   4,000 points), numbered stop metadata, and a URL to the Leaflet map. The map
   page reads the stored plan from Redis and draws the route, start/finish and
   numbered stop markers.

Complexity per uncached request: one OSRM call, one indexed PostGIS corridor
query, and `O(K)` optimization over the `K` candidate stations in the corridor.
A cached request is a single Redis lookup.

## Data pipeline

The supplied CSV has no coordinates, only city/state and highway-exit text
(which is not a street address), so exact station geocoding is impossible.
Each station is placed at the **centroid of its city**, built offline:

```powershell
.\.venv\Scripts\python.exe scripts\build_station_data.py
```

The script:

- Keeps only US rows (the CSV includes 601 Canadian rows).
- Dedupes by OPIS truck-stop ID (568 IDs repeat at different prices; the
  **median** price is used).
- Normalizes city names (`Saint` → `St`, `Mc Kinney` → `McKinney`, strips
  `CITY`/`TOWN`/`CDP`/... suffixes) and looks them up in the GeoNames US dump
  and GeoNames ZIP dump.
- Falls back to 12 manually verified coordinates for unincorporated places
  missing from GeoNames.
- Writes `data/stations_us.csv.gz`, `data/us_places.csv.gz`,
  `data/us_zips.csv.gz` and `data/geocode_report.json`.

Result: **7,531 US rows → 6,626 unique stations, 100% geocoded** (6,614 from
GeoNames, 12 curated), prices from $2.687 to $6.399/gal.

## Assumptions and limitations

- The vehicle starts with a **full 50-gallon tank**. The headline
  `total_purchases_cost` counts fuel bought at the recommended stops. The
  initial tank is reported separately as an estimate (cheapest station within
  150 miles of the origin, with its distance), plus a clearly-labelled
  `total_cost_including_initial_estimate`.
- Stations are city-centroid places, not forecourt coordinates. This is
  inherent to the provided data and is called out in the UI.
- The default 10-mile corridor is intentionally tight to keep the route fast;
  it can be widened to 25 miles in the request.
- California has very sparse coverage in the supplied CSV (16 rows), so some
  western routes are infeasible with a 500-mile range. The API returns 422 with
  the exact gap instead of inventing stations.
- The public OSRM demo server is rate-limited and not an SLA-backed service.
  Plans are cached aggressively; retries are limited to one transient failure.
- **Plans are ephemeral in Redis.** A Redis restart, eviction, or `FLUSHDB`
  drops cached plans, so old `/api/v1/routes/{id}/` links return 404. Compose
  enables Redis AOF plus a named volume, so plans survive normal container
  restarts and redeploys; `docker compose down -v` removes them. Plans are
  recomputed on demand; there is no database backup of them. An expired plan
  explains itself for a 7-day grace period (`ROUTE_EXPIRED_GRACE_DAYS`), then
  becomes a 404.
- **Basemap tiles:** `tile.openstreetmap.org` sometimes blocks apps it considers
  non-compliant (the browser shows "Access blocked"), and CARTO's public basemap
  now requires an API key. The default is Esri's keyless World Street Map with
  the required attribution. Change `MAP_TILE_URL` in `.env` to use another
  provider; USGS The National Map (US-only, public domain) is a good fallback:
  `https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}`
- Prices are from the supplied assessment snapshot, not live prices.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

27 tests cover:

- Greedy optimizer vs. an independent `scipy.optimize.linprog` reference on
  hundreds of random routes, infeasibility gaps, and full-tank edge cases.
- Route projection, corridor filtering, ordering and 1-mile dedupe.
- Offline location resolution (city/state, full state names, ZIP, coordinates,
  out-of-US rejection).
- API happy path with a mocked OSRM route, Redis response caching (one upstream
  call for two identical requests), plan/meta TTLs, expired-plan 410 responses,
  infeasible routes, invalid locations, the map page and health endpoint.

## Layout

```
config/                 Django project + environment-driven settings
routing/
  models.py             FuelStation, GeocodeCache
  serializers.py        Request/response schemas
  views.py              Plan API, stored plan, Leaflet map, demo, health
  services/
    geo.py              Offline GeoNames + cached Nominatim resolution
    osrm.py             Single OSRM route request
    projection.py       PostGIS station-to-route projection
    optimizer.py        Cost-optimal fuel plan
    planner.py          Orchestration + cache
    route_store.py      Redis plan storage + expired-plan metadata
    stations.py         PostGIS station model + origin price query
  management/commands/import_stations.py
  tests/                pytest suite
scripts/build_station_data.py
scripts/docker-entrypoint.sh  Wait for services, migrate, seed, start Gunicorn
templates/routing/      Demo, full-screen map and expired-plan pages
static/routing/map.js   Shared Leaflet rendering
data/                   Committed station/place/ZIP fixtures
Dockerfile              Gunicorn + WhiteNoise image
docker-compose.yml      Django + PostGIS + Redis stack
gunicorn.conf.py        Worker/bind/timeout settings (env-driven)
```
