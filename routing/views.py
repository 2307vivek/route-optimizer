from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.models import FuelStation
from routing.serializers import (
    ErrorSerializer,
    PlanRequestSerializer,
    PlanResponseSerializer,
)
from routing.services import route_store
from routing.services.geo import LocationError
from routing.services.optimizer import InfeasibleRoute
from routing.services.osrm import UpstreamError
from routing.services.planner import plan_route
from routing.services.route_store import RouteStoreError
from routing.services.stations import StationDataMissing


def demo(request):
    """Server-rendered demo page. The map itself is drawn by Leaflet."""
    return render(
        request,
        "routing/demo.html",
        {
            "default_corridor": settings.DEFAULT_CORRIDOR_MILES,
            "max_corridor": settings.MAX_CORRIDOR_MILES,
            "range_miles": settings.RANGE_MILES,
            "mpg": settings.MPG,
            "station_count": FuelStation.objects.count(),
        },
    )


def _error(error: str, detail: str, http_status: int) -> Response:
    return Response({"error": error, "detail": detail}, status=http_status)


def _display_timestamp(value) -> str:
    if not value:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, dt_timezone.utc)
    return timezone.localtime(parsed).strftime("%Y-%m-%d %H:%M")


@extend_schema(
    summary="Plan a US route and its cost-optimal fuel stops",
    description=(
        "Resolves both locations to coordinates, requests the driving route once "
        "from OSRM, projects nearby fuel stations onto the route, and returns the "
        "minimum-cost refuelling plan for a vehicle with a 500-mile range at 10 mpg."
    ),
    request=PlanRequestSerializer,
    responses={
        200: PlanResponseSerializer,
        400: OpenApiResponse(ErrorSerializer, "Invalid request or unresolvable location"),
        422: OpenApiResponse(ErrorSerializer, "Route is not drivable with the vehicle range"),
        503: OpenApiResponse(
            ErrorSerializer,
            "Routing provider, station data, or the Redis plan store is unavailable",
        ),
    },
)
class PlanView(APIView):
    authentication_classes: list = []
    permission_classes: list = []

    def post(self, request):
        serializer = PlanRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            plan, cache_hit = plan_route(
                data["start"],
                data["finish"],
                corridor_miles=data.get("corridor_miles"),
                initial_fuel_price=data.get("initial_fuel_price"),
                refresh=data.get("refresh", False),
            )
        except LocationError as exc:
            return _error("invalid_location", str(exc), status.HTTP_400_BAD_REQUEST)
        except InfeasibleRoute as exc:
            return Response(
                {
                    "error": "infeasible_route",
                    "detail": str(exc),
                    "gap": {
                        "from_mile": exc.from_mile,
                        "to_mile": exc.to_mile,
                        "gap_miles": exc.gap_miles,
                        "range_miles": exc.range_miles,
                    },
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        except StationDataMissing as exc:
            return _error("station_data_missing", str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
        except UpstreamError as exc:
            return _error("routing_unavailable", str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
        except RouteStoreError as exc:
            return _error("cache_unavailable", str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)
        except ValueError as exc:
            return _error("invalid_request", str(exc), status.HTTP_400_BAD_REQUEST)

        return Response(plan, status=status.HTTP_200_OK, headers={"X-Cache": "HIT" if cache_hit else "MISS"})


@extend_schema(
    summary="Fetch a previously planned route by id",
    responses={
        200: PlanResponseSerializer,
        404: OpenApiResponse(ErrorSerializer),
        410: OpenApiResponse(ErrorSerializer, "The stored plan passed its TTL"),
        503: OpenApiResponse(ErrorSerializer, "Route plan store unavailable"),
    },
)
class RouteDetailView(APIView):
    authentication_classes: list = []
    permission_classes: list = []

    def get(self, request, route_id):
        try:
            plan = route_store.get_plan(route_id)
            meta = None if plan is not None else route_store.get_meta(route_id)
        except RouteStoreError as exc:
            return _error("cache_unavailable", str(exc), status.HTTP_503_SERVICE_UNAVAILABLE)

        if plan is not None:
            plan = dict(plan)
            plan["meta"] = {
                **plan.get("meta", {}),
                "processing_ms": 0.0,
                "cache_hit": True,
            }
            return Response(plan)

        if meta is not None and route_store.meta_is_expired(meta):
            return Response(
                {
                    "error": "plan_expired",
                    "detail": (
                        f"This plan expired on {route_store.expiry_label(meta)}. "
                        "Plan the trip again for a fresh map."
                    ),
                    "expires_at": meta.get("expires_at"),
                    "start_label": meta.get("start_label", ""),
                    "finish_label": meta.get("finish_label", ""),
                },
                status=status.HTTP_410_GONE,
            )

        return _error("not_found", "No plan with that id.", status.HTTP_404_NOT_FOUND)


def route_map(request, route_id):
    """Render the stored plan as a standalone Leaflet map page."""
    try:
        plan = route_store.get_plan(route_id)
        meta = route_store.get_meta(route_id)
    except RouteStoreError as exc:
        return HttpResponse(
            f"Route plan store unavailable: {exc}",
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
            content_type="text/plain",
        )

    if plan is None:
        if meta is not None and route_store.meta_is_expired(meta):
            return render(
                request,
                "routing/expired.html",
                {
                    "start_label": meta.get("start_label") or "This trip",
                    "finish_label": meta.get("finish_label") or "",
                    "expires_at": route_store.expiry_label(meta),
                },
                status=status.HTTP_410_GONE,
            )
        raise Http404("No plan with that id.")

    created_at = meta.get("created_at") if meta else plan.get("meta", {}).get("generated_at")
    return render(
        request,
        "routing/map.html",
        {
            "plan": plan,
            "plan_id": str(route_id),
            "generated_at": _display_timestamp(created_at),
            "range_miles": settings.RANGE_MILES,
            "mpg": settings.MPG,
        },
    )


@extend_schema(
    summary="Health check",
    responses={
        200: inline_serializer(
            "HealthResponse",
            {
                "status": serializers.CharField(),
                "stations": serializers.IntegerField(),
                "routing_provider": serializers.CharField(),
                "range_miles": serializers.FloatField(),
                "mpg": serializers.FloatField(),
                "cache": serializers.CharField(),
            },
        )
    },
)
class HealthView(APIView):
    authentication_classes: list = []
    permission_classes: list = []

    def get(self, request):
        stations = FuelStation.objects.count()
        try:
            route_store.ping()
            cache_status = "ok"
        except RouteStoreError:
            cache_status = "unavailable"
        return Response(
            {
                "status": "ok" if stations and cache_status == "ok" else "degraded",
                "stations": stations,
                "routing_provider": settings.OSRM_BASE_URL,
                "range_miles": settings.RANGE_MILES,
                "mpg": settings.MPG,
                "cache": cache_status,
            }
        )
