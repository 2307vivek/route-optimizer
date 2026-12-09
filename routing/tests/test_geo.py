from __future__ import annotations

import pytest

from routing.services.geo import LocationError, normalize, resolve_location


def test_normalize_handles_common_prefixes():
    assert normalize("Saint Louis") == "ST LOUIS"
    assert normalize("Fort Worth") == "FT WORTH"
    assert normalize("Mc Kinney") == "MCKINNEY"
    assert normalize("  New   York & Co. ") == "NEW YORK AND CO"


def test_resolves_city_and_state_offline():
    location = resolve_location("Los Angeles, CA")
    assert location.source == "offline_place"
    assert 33.5 < location.latitude < 34.5
    assert -119.0 < location.longitude < -117.5


def test_resolves_full_state_name_and_suffix():
    location = resolve_location("Austin, Texas")
    assert 30.0 < location.latitude < 30.6
    assert -98.1 < location.longitude < -97.4

    kansas_city = resolve_location("Kansas City, MO")
    assert 38.9 < kansas_city.latitude < 39.4


def test_resolves_zip_and_coordinates():
    zip_location = resolve_location("10001")
    assert zip_location.source == "zip"
    assert 40.5 < zip_location.latitude < 41.0

    coordinates = resolve_location("34.05, -118.25")
    assert coordinates.source == "coordinates"
    assert coordinates.latitude == pytest.approx(34.05)
    assert coordinates.longitude == pytest.approx(-118.25)

    object_form = resolve_location({"lat": 41.88, "lon": -87.63})
    assert object_form.latitude == pytest.approx(41.88)


def test_rejects_locations_outside_the_us():
    with pytest.raises(LocationError):
        resolve_location("48.8566, 2.3522")  # Paris

    with pytest.raises(LocationError):
        resolve_location({"lat": 51.5, "lon": -0.12})  # London


def test_rejects_unresolvable_text(monkeypatch, db):
    import requests

    def fail(*args, **kwargs):
        raise requests.RequestException("offline in tests")

    monkeypatch.setattr("routing.services.geo.requests.get", fail)

    with pytest.raises(LocationError):
        resolve_location("not-a-real-place")
