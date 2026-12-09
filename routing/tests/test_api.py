from __future__ import annotations

import json
import re

import pytest
from rest_framework.test import APIClient

from routing.models import FuelStation
from routing.services import route_store
from routing.services.osrm import RouteResult
from routing.services.route_store import RouteStoreError


def build_route(start=(-118.0, 34.0), finish=(-100.0, 34.0), distance_miles=1000.0):
    step = (finish[0] - start[0]) / 120
    coordinates = [[start[0] + step * index, 34.0] for index in range(121)]
    return RouteResult(
        distance_miles=distance_miles,
        distance_meters=distance_miles * 1609.344,
        duration_seconds=60000.0,
        coordinates=coordinates,
    )


def make_station(opis_id: int, longitude: float, price: float) -> FuelStation:
    return FuelStation.objects.create(
        opis_id=opis_id,
        name=f"Stop {opis_id}",
        address="I-80 Exit 1",
        city="Testville",
        state="KS",
        price_per_gallon=price,
        latitude=34.0,
        longitude=longitude,
        geocode_source="test",
    )


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def route_mock(monkeypatch):
    calls = []
    route = build_route()

    def fake_get_route(*args, **kwargs):
        calls.append((args, kwargs))
        return route

    monkeypatch.setattr("routing.services.planner.get_route", fake_get_route)
    return calls


@pytest.mark.django_db
def test_plan_returns_cheapest_fuel_stop_and_caches(client, route_mock):
    make_station(1, -113.5, 4.5)   # ~250 miles
    make_station(2, -109.0, 3.0)   # ~500 miles (cheapest)
    make_station(3, -104.5, 3.5)   # ~750 miles

    response = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert response["X-Cache"] == "MISS"
    assert body["route"]["distance_miles"] == pytest.approx(1000.0)
    assert body["route"]["geometry"]["type"] == "LineString"
    assert len(body["fuel"]["stops"]) == 1
    stop = body["fuel"]["stops"][0]
    assert stop["station"]["city"] == "Testville"
    assert stop["price_per_gallon"] == pytest.approx(3.0)
    assert stop["gallons"] == pytest.approx(50.0, abs=0.1)
    assert body["fuel"]["total_purchases_cost"] == pytest.approx(150.0, abs=1.0)
    assert len(route_mock) == 1

    again = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert again.status_code == 200
    assert again["X-Cache"] == "HIT"
    assert again.json()["meta"]["cache_hit"] is True
    assert len(route_mock) == 1  # no second routing call

    route_id = body["id"]
    detail = client.get(f"/api/v1/routes/{route_id}/")
    assert detail.status_code == 200
    assert detail.json()["id"] == route_id

    page = client.get(f"/api/v1/routes/{route_id}/map")
    assert page.status_code == 200
    assert b"plan-data" in page.content
    assert b"OpenStreetMap" in page.content


@pytest.mark.django_db
def test_refresh_recomputes_and_keeps_the_same_id(client, route_mock):
    make_station(1, -113.5, 4.5)
    make_station(2, -109.0, 3.0)
    make_station(3, -104.5, 3.5)

    first = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert first.status_code == 200
    route_id = first.json()["id"]

    refreshed = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0", "refresh": True},
        format="json",
    )

    assert refreshed.status_code == 200
    assert refreshed["X-Cache"] == "MISS"
    assert refreshed.json()["id"] == route_id
    assert refreshed.json()["route"]["map_url"].endswith(f"/{route_id}/map")
    assert len(route_mock) == 2

    stored = client.get(f"/api/v1/routes/{route_id}/")
    assert stored.status_code == 200
    assert stored.json()["id"] == route_id


@pytest.mark.django_db
def test_plan_reports_infeasible_gap(client, route_mock):
    make_station(1, -117.9, 3.0)  # just after the start only

    response = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "infeasible_route"
    assert body["gap"]["range_miles"] == pytest.approx(500.0)


@pytest.mark.django_db
def test_plan_rejects_invalid_locations(client, route_mock):
    response = client.post(
        "/api/v1/plan/",
        {"start": "48.8566,2.3522", "finish": "34.0,-100.0"},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_location"
    assert route_mock == []


@pytest.mark.django_db
def test_plan_requires_both_locations(client):
    response = client.post("/api/v1/plan/", {"start": "Dallas, TX"}, format="json")
    assert response.status_code == 400
    assert "finish" in response.json()


@pytest.mark.django_db
def test_demo_page_and_health(client):
    demo = client.get("/")
    assert demo.status_code == 200
    assert b"Plan cheapest fuel stops" in demo.content

    match = re.search(
        rb'<script id="map-config" type="application/json">(.*?)</script>',
        demo.content,
        re.S,
    )
    assert match, "map config JSON should be embedded in the page"
    map_config = json.loads(match.group(1))
    assert "arcgisonline.com" in map_config["tileUrl"]
    assert "Esri" in map_config["attribution"]
    assert b"tile.openstreetmap.org" not in demo.content
    assert b"basemaps.cartocdn.com" not in demo.content

    health = client.get("/api/v1/health/")
    assert health.status_code == 200
    assert health.json()["status"] in {"ok", "degraded"}


@pytest.mark.django_db
def test_missing_cache_entry_returns_404(client):
    response = client.get("/api/v1/routes/00000000-0000-0000-0000-000000000000/")
    assert response.status_code == 404


@pytest.mark.django_db
def test_expired_plan_returns_gone_page_and_json(client, route_mock, fake_route_store):
    make_station(1, -113.5, 4.5)
    make_station(2, -109.0, 3.0)
    make_station(3, -104.5, 3.5)

    created = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert created.status_code == 200
    route_id = created.json()["id"]

    # Simulate the plan TTL elapsing while the meta/tombstone record remains.
    meta = json.loads(fake_route_store.get(route_store.meta_key(route_id)))
    meta["expires_at"] = "2000-01-01T00:00:00+00:00"
    fake_route_store.set(route_store.meta_key(route_id), json.dumps(meta))
    fake_route_store.delete(route_store.plan_key(route_id))

    detail = client.get(f"/api/v1/routes/{route_id}/")
    assert detail.status_code == 410
    assert detail.json()["error"] == "plan_expired"
    assert detail.json()["expires_at"]

    page = client.get(f"/api/v1/routes/{route_id}/map")
    assert page.status_code == 410
    assert b"expired" in page.content.lower()
    assert b"Plan this trip again" in page.content

    # After the grace window even the meta record is gone: plain 404.
    fake_route_store.delete(route_store.meta_key(route_id))
    assert client.get(f"/api/v1/routes/{route_id}/").status_code == 404
    assert client.get(f"/api/v1/routes/{route_id}/map").status_code == 404


@pytest.mark.django_db
def test_plan_keys_have_expected_ttls_and_metadata(client, route_mock, fake_route_store):
    make_station(1, -113.5, 4.5)
    make_station(2, -109.0, 3.0)
    make_station(3, -104.5, 3.5)

    response = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert response.status_code == 200
    body = response.json()
    route_id = body["id"]

    plan_ttl = fake_route_store.ttl(route_store.plan_key(route_id))
    request_key = fake_route_store.keys("route:req:*")
    assert len(request_key) == 1
    request_ttl = fake_route_store.ttl(request_key[0])
    meta_ttl = fake_route_store.ttl(route_store.meta_key(route_id))

    assert 0 < plan_ttl <= 30 * 86400
    assert 0 < request_ttl <= 30 * 86400
    assert plan_ttl < meta_ttl <= 37 * 86400 + 5

    meta = json.loads(fake_route_store.get(route_store.meta_key(route_id)))
    assert meta["start_label"]
    assert meta["finish_label"]
    assert meta["expires_at"] == body["meta"]["expires_at"]
    assert "hit_count" not in meta
    assert body["meta"].get("hit_count") is None

    # A cache hit must not extend the plan's fixed expiry window.
    again = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert again.status_code == 200
    assert again["X-Cache"] == "HIT"
    assert fake_route_store.ttl(route_store.plan_key(route_id)) <= plan_ttl


@pytest.mark.django_db
def test_redis_unavailable_returns_503(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise RouteStoreError("Redis route plan store is unavailable")

    monkeypatch.setattr(route_store, "get_plan_id", unavailable)

    response = client.post(
        "/api/v1/plan/",
        {"start": "34.0,-118.0", "finish": "34.0,-100.0"},
        format="json",
    )
    assert response.status_code == 503
    assert response.json()["error"] == "cache_unavailable"

    monkeypatch.setattr(route_store, "get_plan", unavailable)
    detail = client.get("/api/v1/routes/00000000-0000-0000-0000-000000000000/")
    assert detail.status_code == 503
    assert detail.json()["error"] == "cache_unavailable"
