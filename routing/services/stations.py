from __future__ import annotations

from dataclasses import dataclass

from django.db import connection

METERS_PER_MILE = 1609.344


class StationDataMissing(RuntimeError):
    pass


@dataclass(frozen=True)
class Station:
    id: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float
    latitude: float
    longitude: float

    def as_public_dict(self) -> dict:
        return {
            "name": self.name,
            "address": self.address,
            "city": self.city,
            "state": self.state,
            "latitude": round(self.latitude, 6),
            "longitude": round(self.longitude, 6),
        }


_STATION_COLUMNS = """
    s.id,
    s.opis_id,
    s.name,
    s.address,
    s.city,
    s.state,
    s.price_per_gallon,
    s.latitude,
    s.longitude
"""


def station_from_row(row: tuple) -> Station:
    return Station(
        id=int(row[0]),
        opis_id=int(row[1]),
        name=row[2],
        address=row[3],
        city=row[4],
        state=row[5],
        price=float(row[6]),
        latitude=float(row[7]),
        longitude=float(row[8]),
    )


def origin_price_estimate(
    latitude: float,
    longitude: float,
    radius_miles: float = 150.0,
) -> dict | None:
    """Cheapest station near the origin, used only for the initial-tank estimate.

    This is a PostGIS geodesic query, so it returns the same distance semantics
    as the old in-memory haversine scan without loading every station.
    """
    sql = f"""
        WITH origin AS (
            SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography AS geom
        )
        SELECT
            {_STATION_COLUMNS},
            ST_Distance(s.location, o.geom) / %s AS distance_miles
        FROM routing_fuelstation AS s
        CROSS JOIN origin AS o
        WHERE s.location IS NOT NULL
          AND ST_DWithin(s.location, o.geom, %s)
        ORDER BY s.price_per_gallon ASC, distance_miles ASC
        LIMIT 1
    """
    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            [
                longitude,
                latitude,
                METERS_PER_MILE,
                radius_miles * METERS_PER_MILE,
            ],
        )
        row = cursor.fetchone()

    if row is None:
        return None

    station = station_from_row(row)
    return {
        "station": station.as_public_dict(),
        "price_per_gallon": round(station.price, 3),
        "distance_from_origin_miles": round(float(row[9]), 1),
    }
