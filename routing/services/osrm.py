from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344


class UpstreamError(RuntimeError):
    """The routing provider failed or returned an unusable response."""


class RouteNotFound(UpstreamError):
    pass


class UpstreamRateLimited(UpstreamError):
    pass


class UpstreamTimeout(UpstreamError):
    pass


@dataclass(frozen=True)
class RouteResult:
    distance_miles: float
    distance_meters: float
    duration_seconds: float
    coordinates: list[list[float]]  # GeoJSON order: [lon, lat]

    @property
    def bbox(self) -> list[float]:
        lons = [point[0] for point in self.coordinates]
        lats = [point[1] for point in self.coordinates]
        return [min(lons), min(lats), max(lons), max(lats)]


def get_route(
    start_latitude: float,
    start_longitude: float,
    finish_latitude: float,
    finish_longitude: float,
    *,
    session: requests.Session | None = None,
) -> RouteResult:
    """Make exactly one OSRM route request (with one retry on transient errors)."""
    url = (
        f"{settings.OSRM_BASE_URL}/route/v1/driving/"
        f"{start_longitude:.6f},{start_latitude:.6f};"
        f"{finish_longitude:.6f},{finish_latitude:.6f}"
    )
    params = {
        "overview": "full",
        "geometries": "geojson",
        "steps": "false",
        "alternatives": "false",
        "annotations": "false",
        "continue_straight": "default",
    }
    headers = {"User-Agent": settings.NOMINATIM_USER_AGENT}

    http = session or requests.Session()
    last_error: Exception | None = None
    for attempt in range(2):
        started = time.perf_counter()
        try:
            response = http.get(
                url,
                params=params,
                headers=headers,
                timeout=settings.OSRM_TIMEOUT_SECONDS,
            )
            logger.info(
                "OSRM route request finished in %.0f ms (status %s, attempt %s)",
                (time.perf_counter() - started) * 1000,
                response.status_code,
                attempt + 1,
            )
            if response.status_code == 429:
                raise UpstreamRateLimited("The free OSRM demo server is rate limiting requests.")
            if response.status_code >= 500:
                raise UpstreamError(f"OSRM returned HTTP {response.status_code}.")
            response.raise_for_status()
            payload = response.json()
            break
        except requests.Timeout as exc:
            last_error = exc
            if attempt == 0:
                continue
            raise UpstreamTimeout("The routing provider timed out.") from exc
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt == 0:
                continue
            raise UpstreamError(f"Routing provider request failed: {exc}") from exc
    else:  # pragma: no cover - loop always breaks or raises
        raise UpstreamError(f"Routing provider request failed: {last_error}")

    if payload.get("code") != "Ok":
        message = payload.get("message") or payload.get("code") or "unknown error"
        raise RouteNotFound(f"OSRM could not find a route: {message}")

    routes = payload.get("routes") or []
    if not routes:
        raise RouteNotFound("OSRM returned no routes.")
    route = routes[0]
    coordinates = route.get("geometry", {}).get("coordinates") or []
    if len(coordinates) < 2:
        raise RouteNotFound("OSRM returned an empty route geometry.")

    distance_meters = float(route["distance"])
    return RouteResult(
        distance_miles=distance_meters / METERS_PER_MILE,
        distance_meters=distance_meters,
        duration_seconds=float(route.get("duration", 0.0)),
        coordinates=coordinates,
    )
