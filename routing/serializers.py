from __future__ import annotations

from django.conf import settings
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

LOCATION_SCHEMA = {
    "oneOf": [
        {
            "type": "string",
            "example": "Los Angeles, CA",
            "description": "'City, ST', a 5-digit ZIP or 'lat,lon'.",
        },
        {
            "type": "object",
            "required": ["lat", "lon"],
            "properties": {
                "lat": {"type": "number", "example": 34.05},
                "lon": {"type": "number", "example": -118.24},
            },
        },
    ]
}


@extend_schema_field(LOCATION_SCHEMA)
class LocationField(serializers.Field):
    """Accepts 'City, ST', a ZIP, 'lat,lon' or {"lat": .., "lon": ..}."""

    def to_internal_value(self, data):
        if isinstance(data, str):
            value = data.strip()
            if not value:
                raise serializers.ValidationError("Location must not be empty.")
            return value
        if isinstance(data, dict):
            try:
                latitude = float(data["lat"])
                longitude = float(data["lon"])
            except (KeyError, TypeError, ValueError) as exc:
                raise serializers.ValidationError(
                    "Location objects need numeric 'lat' and 'lon'."
                ) from exc
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                raise serializers.ValidationError("Coordinates are out of range.")
            return {"lat": latitude, "lon": longitude}
        raise serializers.ValidationError(
            "Provide a string ('City, ST', ZIP or 'lat,lon') or an object with lat/lon."
        )

    def to_representation(self, value):
        return value


class PlanRequestSerializer(serializers.Serializer):
    start = LocationField(
        help_text="US start location: 'City, ST', a 5-digit ZIP, 'lat,lon' or {lat, lon}."
    )
    finish = LocationField(
        help_text="US finish location: 'City, ST', a 5-digit ZIP, 'lat,lon' or {lat, lon}."
    )
    corridor_miles = serializers.FloatField(
        required=False,
        min_value=1,
        max_value=settings.MAX_CORRIDOR_MILES,
        help_text=(
            "Only consider stations within this distance of the route. "
            f"Default {settings.DEFAULT_CORRIDOR_MILES}, max {settings.MAX_CORRIDOR_MILES}."
        ),
    )
    initial_fuel_price = serializers.FloatField(
        required=False,
        allow_null=True,
        min_value=0.5,
        max_value=20,
        help_text=(
            "Optional price per gallon for the initial full tank. When omitted the "
            "cheapest station near the origin is used purely for an estimate."
        ),
    )
    refresh = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Ignore the cached plan and re-run the route request.",
    )


class ResolvedPlaceSerializer(serializers.Serializer):
    query = serializers.CharField()
    label = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    source = serializers.CharField()


class ResolvedSerializer(serializers.Serializer):
    start = ResolvedPlaceSerializer()
    finish = ResolvedPlaceSerializer()


class GeometrySerializer(serializers.Serializer):
    type = serializers.CharField()
    coordinates = serializers.ListField(child=serializers.ListField(child=serializers.FloatField()))


class RouteInfoSerializer(serializers.Serializer):
    distance_miles = serializers.FloatField()
    duration_hours = serializers.FloatField()
    bbox = serializers.ListField(child=serializers.FloatField())
    geometry = GeometrySerializer()
    map_url = serializers.CharField()


class StationSerializer(serializers.Serializer):
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    distance_from_origin_miles = serializers.FloatField(required=False)


class FuelStopSerializer(serializers.Serializer):
    sequence = serializers.IntegerField()
    station = StationSerializer()
    mile = serializers.FloatField()
    price_per_gallon = serializers.FloatField()
    gallons = serializers.FloatField()
    cost = serializers.FloatField()
    tank_after_gallons = serializers.FloatField()
    range_after_miles = serializers.FloatField()
    detour_miles = serializers.FloatField()
    top_up = serializers.BooleanField()


class FuelAssumptionsSerializer(serializers.Serializer):
    mpg = serializers.FloatField()
    range_miles = serializers.FloatField()
    tank_gallons = serializers.FloatField()
    initial_fuel_gallons = serializers.FloatField()
    initial_tank_note = serializers.CharField(required=False)


class FuelSerializer(serializers.Serializer):
    assumptions = FuelAssumptionsSerializer()
    stops = FuelStopSerializer(many=True)
    total_purchases_cost = serializers.FloatField()
    total_purchases_gallons = serializers.FloatField()
    fuel_consumed_gallons = serializers.FloatField()
    leftover_gallons = serializers.FloatField()
    estimated_origin_price_per_gallon = serializers.FloatField(allow_null=True)
    estimated_origin_station = StationSerializer(allow_null=True, required=False)
    initial_tank_cost_estimate = serializers.FloatField(allow_null=True)
    total_cost_including_initial_estimate = serializers.FloatField(allow_null=True)


class PlanMetaSerializer(serializers.Serializer):
    routing_provider = serializers.CharField()
    routing_base_url = serializers.CharField()
    corridor_miles = serializers.FloatField()
    station_count = serializers.IntegerField()
    candidate_station_count = serializers.IntegerField()
    generated_at = serializers.CharField()
    cache_hit = serializers.BooleanField()
    processing_ms = serializers.FloatField()
    upstream_ms = serializers.FloatField(required=False)
    expires_at = serializers.CharField(required=False)


class PlanResponseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    resolved = ResolvedSerializer()
    route = RouteInfoSerializer()
    fuel = FuelSerializer()
    meta = PlanMetaSerializer()


class ErrorSerializer(serializers.Serializer):
    error = serializers.CharField()
    detail = serializers.CharField()
