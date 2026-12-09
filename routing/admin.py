from __future__ import annotations

from django.contrib import admin

from routing.models import FuelStation, GeocodeCache, RouteCache


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = ("opis_id", "name", "city", "state", "price_per_gallon", "geocode_source")
    list_filter = ("state", "geocode_source")
    search_fields = ("name", "city", "opis_id")
    ordering = ("state", "city")


@admin.register(RouteCache)
class RouteCacheAdmin(admin.ModelAdmin):
    list_display = ("id", "start_label", "finish_label", "distance_miles", "hit_count", "created_at")
    search_fields = ("start_label", "finish_label", "start_query", "finish_query")
    readonly_fields = ("plan",)


@admin.register(GeocodeCache)
class GeocodeCacheAdmin(admin.ModelAdmin):
    list_display = ("query", "display_name", "source", "created_at")
    search_fields = ("query", "display_name")
