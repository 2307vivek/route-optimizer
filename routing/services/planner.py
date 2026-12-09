from __future__ import annotations

import hashlib
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from routing.models import FuelStation, RouteCache
from routing.services.geometry import simplify_coordinates
from routing.services.geo import ResolvedLocation, resolve_location
from routing.services.optimizer import plan_fuel
from routing.services.osrm import RouteResult, get_route
from routing.services.projection import project_stations
from routing.services.stations import StationDataMissing, origin_price_estimate


def _cache_key(
    start: ResolvedLocation,
    finish: ResolvedLocation,
    corridor_miles: float,
    initial_fuel_price: float | None,
) -> str:
    raw = (
        f"{start.latitude:.5f},{start.longitude:.5f}|"
        f"{finish.latitude:.5f},{finish.longitude:.5f}|"
        f"{corridor_miles:.2f}|{settings.MPG}|{settings.RANGE_MILES}|"
        f"{initial_fuel_price if initial_fuel_price is not None else 'auto'}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fuel_section(
    plan,
    *,
    start: ResolvedLocation,
    initial_fuel_price: float | None,
) -> dict:
    price = initial_fuel_price
    origin = None
    if price is None:
        origin = origin_price_estimate(start.latitude, start.longitude)
        if origin is not None:
            price = float(origin["price_per_gallon"])

    initial_cost = None
    total_with_initial = None
    if price is not None:
        initial_cost = round(settings.TANK_GALLONS * price, 2)
        total_with_initial = round(plan.total_purchases_cost + initial_cost, 2)

    return {
        "assumptions": {
            **plan.assumptions,
            "initial_tank_note": (
                "The vehicle starts with a full tank. The headline total covers "
                "fuel purchased at the recommended stops. The initial-tank estimate "
                "is provided separately and is not part of the headline total."
            ),
        },
        "stops": plan.stops,
        "total_purchases_cost": plan.total_purchases_cost,
        "total_purchases_gallons": plan.total_purchases_gallons,
        "fuel_consumed_gallons": plan.fuel_consumed_gallons,
        "leftover_gallons": plan.leftover_gallons,
        "estimated_origin_price_per_gallon": round(price, 3) if price is not None else None,
        "estimated_origin_station": (
            {
                **origin["station"],
                "distance_from_origin_miles": origin["distance_from_origin_miles"],
            }
            if origin
            else None
        ),
        "initial_tank_cost_estimate": initial_cost,
        "total_cost_including_initial_estimate": total_with_initial,
    }


def plan_route(
    start_query,
    finish_query,
    *,
    corridor_miles: float | None = None,
    initial_fuel_price: float | None = None,
    refresh: bool = False,
) -> tuple[dict, bool]:
    """Return (plan_json, cache_hit)."""
    started = time.perf_counter()
    corridor = float(corridor_miles or settings.DEFAULT_CORRIDOR_MILES)
    corridor = max(1.0, min(corridor, float(settings.MAX_CORRIDOR_MILES)))

    start = resolve_location(start_query)
    finish = resolve_location(finish_query)
    if (
        abs(start.latitude - finish.latitude) < 1e-6
        and abs(start.longitude - finish.longitude) < 1e-6
    ):
        raise ValueError("Start and finish resolve to the same location.")

    key = _cache_key(start, finish, corridor, initial_fuel_price)
    existing_row = RouteCache.objects.filter(cache_key=key).first()
    if existing_row is not None and not refresh:
        expires_at = existing_row.created_at + timedelta(days=settings.ROUTE_CACHE_TTL_DAYS)
        if expires_at > timezone.now():
            RouteCache.objects.filter(pk=existing_row.pk).update(
                hit_count=existing_row.hit_count + 1,
                last_accessed_at=timezone.now(),
            )
            plan = dict(existing_row.plan)
            plan["meta"] = {
                **plan.get("meta", {}),
                "cache_hit": True,
                "processing_ms": round((time.perf_counter() - started) * 1000, 1),
            }
            return plan, True
        existing_row.delete()
        existing_row = None

    # Reuse the row (and therefore the map URL) when refreshing a stored plan.
    route_id = existing_row.id if existing_row is not None else uuid.uuid4()

    station_total = FuelStation.objects.count()
    if not station_total:
        raise StationDataMissing(
            "No fuel stations are loaded. Run: python manage.py import_stations"
        )

    upstream_started = time.perf_counter()
    route: RouteResult = get_route(
        start.latitude, start.longitude, finish.latitude, finish.longitude
    )
    upstream_ms = round((time.perf_counter() - upstream_started) * 1000, 1)

    candidates = project_stations(
        route.coordinates,
        corridor_miles=corridor,
        total_miles=route.distance_miles,
    )
    fuel_plan = plan_fuel(
        candidates,
        route.distance_miles,
        mpg=settings.MPG,
        tank_gallons=settings.TANK_GALLONS,
        initial_fuel_gallons=settings.TANK_GALLONS,
    )

    geometry = simplify_coordinates(
        route.coordinates, max_points=settings.MAX_RESPONSE_GEOMETRY_POINTS
    )
    map_url = f"/api/v1/routes/{route_id}/map"
    processing_ms = round((time.perf_counter() - started) * 1000, 1)

    plan = {
        "id": str(route_id),
        "resolved": {
            "start": {
                "query": start.query,
                "label": start.label,
                "latitude": round(start.latitude, 6),
                "longitude": round(start.longitude, 6),
                "source": start.source,
            },
            "finish": {
                "query": finish.query,
                "label": finish.label,
                "latitude": round(finish.latitude, 6),
                "longitude": round(finish.longitude, 6),
                "source": finish.source,
            },
        },
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600.0, 2),
            "bbox": [round(value, 6) for value in route.bbox],
            "geometry": {"type": "LineString", "coordinates": geometry},
            "map_url": map_url,
        },
        "fuel": _fuel_section(fuel_plan, start=start, initial_fuel_price=initial_fuel_price),
        "meta": {
            "routing_provider": "OSRM",
            "routing_base_url": settings.OSRM_BASE_URL,
            "corridor_miles": corridor,
            "station_count": station_total,
            "candidate_station_count": len(candidates),
            "generated_at": timezone.now().isoformat(),
            "cache_hit": False,
            "processing_ms": processing_ms,
            "upstream_ms": upstream_ms,
        },
    }

    payload = {
        "cache_key": key,
        "start_query": str(start_query)[:255],
        "finish_query": str(finish_query)[:255],
        "start_label": start.label[:255],
        "finish_label": finish.label[:255],
        "start_latitude": start.latitude,
        "start_longitude": start.longitude,
        "finish_latitude": finish.latitude,
        "finish_longitude": finish.longitude,
        "distance_miles": route.distance_miles,
        "duration_seconds": route.duration_seconds,
        "corridor_miles": corridor,
        "plan": plan,
    }

    def apply(target: RouteCache) -> None:
        for field, value in payload.items():
            setattr(target, field, value)
        target.created_at = timezone.now()
        target.hit_count = 0

    try:
        if existing_row is not None:
            apply(existing_row)
            existing_row.save()
        else:
            RouteCache.objects.create(id=route_id, **payload)
    except IntegrityError:
        # A concurrent request stored the same route first; refresh it with
        # this plan so the returned id and the stored plan stay consistent.
        rival = RouteCache.objects.filter(cache_key=key).first()
        if rival is not None:
            plan["id"] = str(rival.id)
            plan["route"]["map_url"] = f"/api/v1/routes/{rival.id}/map"
            plan["meta"]["cache_hit"] = False
            apply(rival)
            rival.save()
    return plan, False
