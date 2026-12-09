from __future__ import annotations

from django.conf import settings


def map_settings(request):
    """Expose basemap configuration to templates (JS reads it as JSON)."""
    return {
        "map_config": {
            "tileUrl": settings.MAP_TILE_URL,
            "attribution": settings.MAP_TILE_ATTRIBUTION,
            "subdomains": settings.MAP_TILE_SUBDOMAINS,
            "maxZoom": settings.MAP_TILE_MAX_ZOOM,
        }
    }
