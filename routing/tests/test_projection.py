from __future__ import annotations

import pytest

from routing.models import FuelStation
from routing.services.projection import cumulative_miles, project_stations
from routing.services.stations import origin_price_estimate


def straight_route() -> list[list[float]]:
    return [[-100.0 + 10.0 * index / 100, 40.0] for index in range(101)]


def make_station(opis_id: int, latitude: float, longitude: float, price: float) -> FuelStation:
    return FuelStation.objects.create(
        opis_id=opis_id,
        name=f"Station {opis_id}",
        address="Exit 1",
        city="Test",
        state="KS",
        price_per_gallon=price,
        latitude=latitude,
        longitude=longitude,
        geocode_source="test",
    )


def test_cumulative_distance_is_monotonic():
    cumulative = cumulative_miles(straight_route())

    assert cumulative[0] == 0.0
    assert all(later >= earlier for earlier, later in zip(cumulative, cumulative[1:]))
    assert cumulative[-1] > 500.0


@pytest.mark.django_db
def test_origin_price_estimate_uses_cheapest_station_within_radius():
    make_station(1, 40.0, -100.0, 3.0)   # at the origin
    make_station(2, 40.0, -99.0, 2.5)    # ~53 miles, cheapest nearby
    make_station(3, 40.0, -95.0, 2.0)    # ~265 miles, outside the 150-mile radius

    estimate = origin_price_estimate(40.0, -100.0)

    assert estimate is not None
    assert estimate["price_per_gallon"] == pytest.approx(2.5)
    assert estimate["distance_from_origin_miles"] == pytest.approx(53.0, abs=2.0)


@pytest.mark.django_db
def test_projection_keeps_nearby_and_drops_far_stations():
    coordinates = straight_route()
    make_station(1, 40.02, -95.0, 3.2)    # ~1.4 mi off route
    make_station(2, 42.0, -95.0, 2.9)     # ~140 mi off route

    candidates = project_stations(coordinates, corridor_miles=10, total_miles=500)

    assert [item["station"].opis_id for item in candidates] == [1]
    assert candidates[0]["mile"] == pytest.approx(250.0, abs=0.1)
    assert candidates[0]["detour_miles"] < 2.0


@pytest.mark.django_db
def test_projection_dedupes_within_one_mile_keeping_cheapest():
    coordinates = straight_route()
    make_station(1, 40.0, -95.0000, 3.5)
    make_station(2, 40.0, -94.9950, 3.1)
    make_station(3, 40.0, -90.5000, 4.0)

    candidates = project_stations(coordinates, corridor_miles=10, total_miles=500)

    assert [item["station"].opis_id for item in candidates] == [2, 3]


@pytest.mark.django_db
def test_projection_preserves_route_order():
    coordinates = straight_route()
    make_station(1, 40.0, -96.5, 3.0)
    make_station(2, 40.0, -99.0, 3.0)
    make_station(3, 40.0, -97.5, 3.0)

    candidates = project_stations(coordinates, corridor_miles=10, total_miles=500)
    miles = [item["mile"] for item in candidates]

    assert miles == sorted(miles)
    assert len(candidates) == 3
