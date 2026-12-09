from __future__ import annotations

import csv
import gzip
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import requests
from django.conf import settings

from routing.models import GeocodeCache

logger = logging.getLogger(__name__)

US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)
STATE_NAMES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR",
    "CALIFORNIA": "CA", "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE",
    "FLORIDA": "FL", "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID",
    "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD",
    "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN",
    "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE",
    "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ",
    "NEW MEXICO": "NM", "NEW YORK": "NY", "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR",
    "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
    "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT",
    "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
    "DISTRICT OF COLUMBIA": "DC",
}

SUFFIX_RE = re.compile(
    r"\s+(CITY|TOWN|VILLAGE|BOROUGH|MUNICIPALITY|CDP|URBAN COUNTY|"
    r"METROPOLITAN GOVERNMENT|CONSOLIDATED GOVERNMENT|UNIFIED GOVERNMENT|"
    r"METRO GOVERNMENT|BALANCE|REMAINDER|COUNTY)$"
)
LAT_LON_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
CITY_STATE_RE = re.compile(r"^(?P<city>.+?)[,\s]+(?P<state>[A-Za-z]{2})$")


class LocationError(ValueError):
    """The supplied start/finish could not be resolved inside the USA."""


@dataclass(frozen=True)
class ResolvedLocation:
    query: str
    label: str
    latitude: float
    longitude: float
    source: str


def normalize(value: str) -> str:
    value = value.upper().strip().replace("&", " AND ")
    value = re.sub(r"[^A-Z0-9 ]", "", value)
    value = re.sub(r"\bSAINT\b", "ST", value)
    value = re.sub(r"\bFORT\b", "FT", value)
    value = re.sub(r"\bMOUNT\b", "MT", value)
    value = re.sub(r"\bMC\s+", "MC", value)
    return re.sub(r"\s+", " ", value).strip()


def _suffix_variants(value: str) -> list[str]:
    exact = normalize(value)
    variants = [exact]
    stripped = exact
    previous = None
    while previous != stripped:
        previous = stripped
        stripped = SUFFIX_RE.sub("", stripped).strip()
    if stripped and stripped != exact:
        variants.append(stripped)
    return variants


@lru_cache(maxsize=1)
def _places_index() -> dict[tuple[str, str], tuple[float, float, str]]:
    path = settings.PLACES_DATA_FILE
    if not path.exists():
        raise LocationError(
            f"Offline place index not found at {path}. "
            "Run scripts/build_station_data.py to build it."
        )
    index: dict[tuple[str, str], tuple[float, float, str]] = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            key = (row["name_norm"], row["state"])
            index[key] = (float(row["latitude"]), float(row["longitude"]), row["display_name"])
    logger.info("loaded %s offline places", len(index))
    return index


@lru_cache(maxsize=1)
def _zips_index() -> dict[str, tuple[float, float, str, str]]:
    path = settings.ZIPS_DATA_FILE
    if not path.exists():
        raise LocationError(
            f"Offline ZIP index not found at {path}. "
            "Run scripts/build_station_data.py to build it."
        )
    index: dict[str, tuple[float, float, str, str]] = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            index[row["zip"]] = (
                float(row["latitude"]),
                float(row["longitude"]),
                row["place_name"],
                row["state"],
            )
    logger.info("loaded %s offline ZIPs", len(index))
    return index


def _state_abbreviation(value: str) -> str | None:
    value = value.strip().upper()
    if value in US_STATES:
        return value
    return STATE_NAMES.get(value)


def is_within_us(latitude: float, longitude: float) -> bool:
    """Broad bounding boxes for CONUS, Alaska, Hawaii and Puerto Rico."""
    conus = 24.0 <= latitude <= 49.5 and -125.0 <= longitude <= -66.5
    alaska = 51.0 <= latitude <= 72.0 and -170.0 <= longitude <= -129.0
    hawaii = 18.5 <= latitude <= 22.5 and -161.0 <= longitude <= -154.0
    puerto_rico = 17.5 <= latitude <= 18.6 and -67.5 <= longitude <= -65.2
    return conus or alaska or hawaii or puerto_rico


def _build_location(query: str, label: str, latitude: float, longitude: float, source: str):
    if not is_within_us(latitude, longitude):
        raise LocationError(
            f"{query!r} resolved outside the USA ({latitude:.4f}, {longitude:.4f})."
        )
    return ResolvedLocation(
        query=query,
        label=label,
        latitude=latitude,
        longitude=longitude,
        source=source,
    )


def _try_local(query: str) -> ResolvedLocation | None:
    raw = query.strip()
    if not raw:
        return None

    match = LAT_LON_RE.match(raw)
    if match:
        latitude, longitude = float(match.group(1)), float(match.group(2))
        return _build_location(raw, f"{latitude:.5f}, {longitude:.5f}", latitude, longitude, "coordinates")

    if re.fullmatch(r"\d{5}", raw):
        zip_row = _zips_index().get(raw)
        if zip_row:
            latitude, longitude, place_name, state = zip_row
            label = f"{place_name}, {state} {raw}"
            return _build_location(raw, label, latitude, longitude, "zip")

    match = CITY_STATE_RE.match(raw)
    if match:
        city = match.group("city").strip()
        state = _state_abbreviation(match.group("state"))
        if state:
            for normalized_city in _suffix_variants(city):
                found = _places_index().get((normalized_city, state))
                if found:
                    latitude, longitude, display_name = found
                    return _build_location(raw, display_name, latitude, longitude, "offline_place")

    if "," in raw:
        city_raw, state_raw = raw.rsplit(",", 1)
        state = _state_abbreviation(state_raw.strip())
        if state:
            for normalized_city in _suffix_variants(city_raw.strip()):
                found = _places_index().get((normalized_city, state))
                if found:
                    latitude, longitude, display_name = found
                    return _build_location(raw, display_name, latitude, longitude, "offline_place")
    return None


def _try_nominatim(query: str) -> ResolvedLocation | None:
    cached = GeocodeCache.objects.filter(query=query).first()
    if cached:
        return _build_location(query, cached.display_name, cached.latitude, cached.longitude, cached.source)

    try:
        response = requests.get(
            f"{settings.NOMINATIM_BASE_URL}/search",
            params={
                "q": query,
                "format": "jsonv2",
                "limit": 1,
                "countrycodes": "us",
                "addressdetails": 1,
            },
            headers={"User-Agent": settings.NOMINATIM_USER_AGENT},
            timeout=settings.NOMINATIM_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        results = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Nominatim lookup failed for %r: %s", query, exc)
        return None

    if not results:
        return None
    result = results[0]
    address = result.get("address", {})
    country_code = str(address.get("country_code", "")).lower()
    if country_code and country_code != "us":
        raise LocationError(f"{query!r} is outside the USA.")
    latitude, longitude = float(result["lat"]), float(result["lon"])
    display_name = result.get("display_name", query)
    location = _build_location(query, display_name, latitude, longitude, "nominatim")
    GeocodeCache.objects.update_or_create(
        query=query,
        defaults={
            "latitude": latitude,
            "longitude": longitude,
            "display_name": display_name[:512],
            "source": "nominatim",
        },
    )
    return location


def resolve_location(value: Any) -> ResolvedLocation:
    """Resolve a string ('City, ST', ZIP, 'lat,lon') or {lat, lon} object."""
    if isinstance(value, dict):
        try:
            latitude = float(value["lat"])
            longitude = float(value["lon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LocationError("Location objects must contain numeric 'lat' and 'lon'.") from exc
        query = f"{latitude},{longitude}"
        return _build_location(query, query, latitude, longitude, "coordinates")

    if not isinstance(value, str) or not value.strip():
        raise LocationError("Location must be a non-empty string or an object with lat/lon.")

    query = value.strip()
    local = _try_local(query)
    if local:
        return local

    remote = _try_nominatim(query)
    if remote:
        return remote

    raise LocationError(
        f"Could not resolve {query!r} inside the USA. "
        "Try 'City, ST', a 5-digit ZIP, or 'lat,lon'."
    )
