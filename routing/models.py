from __future__ import annotations

import uuid

from django.db import models


class FuelStation(models.Model):
    """A US truck stop with a fuel price and (city-centroid) coordinates."""

    opis_id = models.BigIntegerField(unique=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2)
    price_per_gallon = models.DecimalField(max_digits=10, decimal_places=8)
    latitude = models.FloatField()
    longitude = models.FloatField()
    geocode_source = models.CharField(max_length=40, default="geonames")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["state", "city", "name"]
        indexes = [
            models.Index(fields=["state"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price_per_gallon:.3f}"


class RouteCache(models.Model):
    """Cached route plan. One row = one unique start/finish/options request."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cache_key = models.CharField(max_length=64, unique=True)
    start_query = models.CharField(max_length=255)
    finish_query = models.CharField(max_length=255)
    start_label = models.CharField(max_length=255, blank=True)
    finish_label = models.CharField(max_length=255, blank=True)
    start_latitude = models.FloatField()
    start_longitude = models.FloatField()
    finish_latitude = models.FloatField()
    finish_longitude = models.FloatField()
    distance_miles = models.FloatField()
    duration_seconds = models.FloatField()
    corridor_miles = models.FloatField()
    plan = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    last_accessed_at = models.DateTimeField(auto_now=True)
    hit_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["created_at"])]

    def __str__(self) -> str:
        return f"{self.start_label} -> {self.finish_label} ({self.distance_miles:.0f} mi)"


class GeocodeCache(models.Model):
    """Cache for Nominatim fallback lookups (free-form addresses)."""

    query = models.CharField(max_length=512, unique=True)
    latitude = models.FloatField()
    longitude = models.FloatField()
    display_name = models.CharField(max_length=512, blank=True)
    source = models.CharField(max_length=40, default="nominatim")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.query
