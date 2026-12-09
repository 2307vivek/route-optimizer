from __future__ import annotations

import bisect
import json
import math

from django.conf import settings
from django.db import connection

from routing.services.geometry import simplify_coordinates
from routing.services.stations import METERS_PER_MILE, station_from_row

EARTH_RADIUS_MILES = 3958.7613

# PostGIS does the corridor filter and returns the fraction of the line's planar
# length at the nearest point. The fraction is converted to OSRM miles in Python
# because geodetic ST_LineLocatePoint over a 30k-point line is ~100x slower.
_CORRIDOR_SQL = """
    WITH route AS (
        SELECT ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326) AS geom
    )
    SELECT
        s.id,
        s.opis_id,
        s.name,
        s.address,
        s.city,
        s.state,
        s.price_per_gallon,
        s.latitude,
        s.longitude,
        ST_Distance(s.location, r.geom::geography) / %s AS detour_miles,
        ST_LineLocatePoint(r.geom, s.location::geometry) AS fraction
    FROM routing_fuelstation AS s
    CROSS JOIN route AS r
    WHERE s.location IS NOT NULL
      AND ST_DWithin(s.location, r.geom::geography, %s)
    ORDER BY fraction, s.price_per_gallon
"""


def cumulative_miles(coordinates: list[list[float]]) -> list[float]:
    """Cumulative great-circle distance for GeoJSON [lon, lat] coordinates."""
    if not coordinates:
        return []
    miles = [0.0]
    total = 0.0
    prev_lon, prev_lat = coordinates[0]
    prev_rad = math.radians(prev_lat)
    for lon, lat in coordinates[1:]:
        lat_rad = math.radians(lat)
        delta_lat = lat_rad - prev_rad
        delta_lon = math.radians(lon - prev_lon)
        a = (
            math.sin(delta_lat / 2.0) ** 2
            + math.cos(prev_rad) * math.cos(lat_rad) * math.sin(delta_lon / 2.0) ** 2
        )
        total += 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))
        miles.append(total)
        prev_lon, prev_rad = lon, lat_rad
    return miles


def _planar_miles(coordinates: list[list[float]]) -> list[float]:
    """Cumulative distance in raw degrees, matching ST_LineLocatePoint fractions."""
    if not coordinates:
        return []
    miles = [0.0]
    total = 0.0
    prev_lon, prev_lat = coordinates[0]
    for lon, lat in coordinates[1:]:
        total += math.hypot(lon - prev_lon, lat - prev_lat)
        miles.append(total)
        prev_lon, prev_lat = lon, lat
    return miles


def _route_mile(
    planar_distance: float,
    planar_profile: list[float],
    route_profile: list[float],
) -> float:
    """Map a planar-distance position onto the matching OSRM-scaled mile."""
    index = bisect.bisect_right(planar_profile, planar_distance) - 1
    index = max(0, min(index, len(planar_profile) - 2))
    span = planar_profile[index + 1] - planar_profile[index]
    fraction = 0.0 if span <= 0.0 else (planar_distance - planar_profile[index]) / span
    return route_profile[index] + (route_profile[index + 1] - route_profile[index]) * fraction


def project_stations(
    coordinates: list[list[float]],
    *,
    corridor_miles: float,
    total_miles: float,
) -> list[dict]:
    """Find stations in the route corridor and place them at their route mile.

    PostGIS does the spatial filtering and nearest-point fraction in one indexed
    query. The returned ``mile`` is the station's fraction along the simplified
    line mapped onto the OSRM-reported distance, rather than the raw polyline
    (degree) length.
    """
    if len(coordinates) < 2 or total_miles <= 0:
        return []

    line = simplify_coordinates(coordinates, max_points=settings.PROJECTION_MAX_POINTS)
    if len(line) < 2:
        return []

    planar_profile = _planar_miles(line)
    planar_total = planar_profile[-1]
    if planar_total <= 0:
        return []

    route_profile = cumulative_miles(line)
    scale = total_miles / route_profile[-1]
    route_profile = [value * scale for value in route_profile]

    geojson = json.dumps({"type": "LineString", "coordinates": line})
    with connection.cursor() as cursor:
        cursor.execute(
            _CORRIDOR_SQL,
            [geojson, METERS_PER_MILE, corridor_miles * METERS_PER_MILE],
        )
        rows = cursor.fetchall()

    candidates: list[dict] = []
    for row in rows:
        detour_miles = float(row[9])
        planar_distance = float(row[10]) * planar_total
        mile = _route_mile(planar_distance, planar_profile, route_profile)
        if mile <= 0.05 or mile >= total_miles - 0.05:
            continue
        candidates.append(
            {
                "station": station_from_row(row),
                "mile": mile,
                "detour_miles": round(detour_miles, 2),
            }
        )

    # Preserve the existing 1-mile dedupe rule: keep the cheapest station in
    # each cluster.
    candidates.sort(key=lambda item: (item["mile"], item["station"].price))
    deduped: list[dict] = []
    for candidate in candidates:
        if deduped and candidate["mile"] - deduped[-1]["mile"] < 1.0:
            if candidate["station"].price < deduped[-1]["station"].price:
                deduped[-1] = candidate
            continue
        deduped.append(candidate)
    return deduped
