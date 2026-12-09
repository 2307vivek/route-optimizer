"""Build the committed station + place lookup data from the assessment CSV.

Inputs (downloaded automatically if not supplied):
  - GeoNames US.txt    https://download.geonames.org/export/dump/US.zip
  - GeoNames US zips   https://download.geonames.org/export/zip/US.zip

Outputs:
  - data/stations_us.csv.gz
  - data/us_places.csv.gz
  - data/us_zips.csv.gz
  - data/geocode_report.json

The fuel data has no coordinates, only "City, State".  We therefore geocode
each station to its city centroid using the free GeoNames dataset.  This is a
one-time, offline build step; the API never geocodes stations at request time.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import re
import statistics
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)

SUFFIX_RE = re.compile(
    r"\s+(CITY|TOWN|VILLAGE|BOROUGH|MUNICIPALITY|CDP|URBAN COUNTY|"
    r"METROPOLITAN GOVERNMENT|CONSOLIDATED GOVERNMENT|UNIFIED GOVERNMENT|"
    r"METRO GOVERNMENT|BALANCE|REMAINDER|COUNTY)$"
)

# A handful of small/unincorporated places are missing from GeoNames' P/S
# feature classes.  Coordinates below were resolved once with Nominatim.
MANUAL_OVERRIDES: dict[tuple[str, str], tuple[float, float]] = {
    ("BOIS D ARC", "MO"): (37.2564382, -93.5076960),
    ("BROOKPARK", "OH"): (41.4197915, -81.8238184),
    ("CASTLETON ON HUDSON", "NY"): (42.5308134, -73.7553018),
    ("CRESCENT", "PA"): (40.5563166, -80.2287497),
    ("DE FOREST", "WI"): (43.2477691, -89.3437277),
    ("DOVER FOXCROFT", "ME"): (45.1834890, -69.2276000),
    ("FEASTERVILLE TREVOSE", "PA"): (40.1514065, -74.9886785),
    ("MC ALPIN", "FL"): (30.1391155, -82.9517959),
    ("MC CALLA", "AL"): (33.3049878, -87.0126737),
    ("MC CRORY", "AR"): (35.2561979, -91.2001246),
    ("MC KEES ROCKS", "PA"): (40.4656244, -80.0656106),
    ("MC LEAN", "IL"): (40.3148000, -89.1690000),
    ("PUEBLO OF ACOMA", "NM"): (34.8960604, -107.5819746),
    ("S COFFEYVILLE", "OK"): (36.9945248, -95.6202552),
}


def normalize(value: str) -> str:
    value = value.upper().strip()
    value = value.replace("&", " AND ")
    value = re.sub(r"[^A-Z0-9 ]", "", value)
    value = re.sub(r"\bSAINT\b", "ST", value)
    value = re.sub(r"\bFORT\b", "FT", value)
    value = re.sub(r"\bMOUNT\b", "MT", value)
    value = re.sub(r"\bMC\s+", "MC", value)
    return re.sub(r"\s+", " ", value).strip()


def variants(value: str) -> list[tuple[str, int]]:
    """Return (normalized name, priority) pairs. Exact name wins over suffix-stripped."""
    exact = normalize(value)
    if not exact:
        return []
    out = [(exact, 0)]
    stripped = exact
    previous = None
    while previous != stripped:
        previous = stripped
        stripped = SUFFIX_RE.sub("", stripped).strip()
    if stripped and stripped != exact:
        out.append((stripped, 1))
    return out


def download(url: str, target: Path) -> Path:
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {url} -> {target}")
    request = urllib.request.Request(url, headers={"User-Agent": "route-optimizer-build/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:
        target.write_bytes(response.read())
    return target


def extract_zip(zip_path: Path, member: str, target: Path) -> Path:
    if target.exists():
        return target
    with zipfile.ZipFile(zip_path) as archive:
        with archive.open(member) as source, target.open("wb") as destination:
            destination.write(source.read())
    return target


def load_station_places(us_txt: Path):
    """Rich lookup used only while building the station fixture.

    Includes S features and alternate names, because truck-stop towns are often
    unincorporated communities that are not in the populated-place (P) class.
    """
    lookup: dict[tuple[str, str], tuple[float, float, str, int]] = {}
    for line in us_txt.open(encoding="utf-8"):
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 15:
            continue
        feature_class = cols[6]
        state = cols[10]
        if feature_class not in {"P", "S"} or state not in US_STATES:
            continue
        population = int(cols[14] or 0)
        latitude, longitude = float(cols[4]), float(cols[5])
        display_name = cols[1]
        names = [cols[1], *cols[3].split(",")] if cols[3] else [cols[1]]
        for name in names:
            for normalized, _priority in variants(name):
                key = (normalized, state)
                current = lookup.get(key)
                if current is None or population > current[3]:
                    lookup[key] = (latitude, longitude, display_name, population)
    return lookup


def load_runtime_places(us_txt: Path):
    """Compact lookup shipped with the app for user city/state geocoding.

    Only populated places.  Primary/ASCII names are always indexed; for large
    cities we also index ASCII alternate names so common forms such as
    "New York, NY" resolve even though GeoNames calls the place "New York City".
    Keeping this compact avoids shipping the 300 MB GeoNames file.
    """
    lookup: dict[tuple[str, str], tuple[float, float, str, int]] = {}
    for line in us_txt.open(encoding="utf-8"):
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 15 or cols[6] != "P" or cols[10] not in US_STATES:
            continue
        population = int(cols[14] or 0)
        latitude, longitude = float(cols[4]), float(cols[5])
        display_name = cols[1]
        names = {cols[1], cols[2]}
        if population >= 100_000 and cols[3]:
            for alternate in cols[3].split(","):
                alternate = alternate.strip()
                if len(alternate) >= 3 and alternate.isascii():
                    names.add(alternate)
        for name in names:
            normalized = normalize(name)
            if not normalized:
                continue
            key = (normalized, cols[10])
            current = lookup.get(key)
            if current is None or population > current[3]:
                lookup[key] = (latitude, longitude, display_name, population)
    return lookup


def write_places(lookup, target: Path) -> int:
    rows = []
    for (name, state), (latitude, longitude, display_name, population) in lookup.items():
        rows.append((name, state, latitude, longitude, display_name, population))
    for (name, state), (latitude, longitude) in MANUAL_OVERRIDES.items():
        if (name, state) not in lookup:
            rows.append((name, state, latitude, longitude, f"{name.title()}, {state}", 0))
    rows.sort(key=lambda row: (row[1], row[0]))
    with gzip.open(target, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["name_norm", "state", "latitude", "longitude", "display_name", "population"]
        )
        writer.writerows(rows)
    return len(rows)


def load_zips(us_zip_txt: Path):
    """Return dict[zip] = (state, lat, lon, place_name)."""
    zips: dict[str, tuple[str, float, float, str]] = {}
    for line in us_zip_txt.open(encoding="utf-8"):
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 12 or cols[0] != "US":
            continue
        postal_code, place_name, state = cols[1], cols[2], cols[4]
        if state not in US_STATES or not postal_code:
            continue
        latitude, longitude = float(cols[9]), float(cols[10])
        zips.setdefault(postal_code, (state, latitude, longitude, place_name))
    return zips


def write_zips(zips, target: Path) -> int:
    rows = [
        (postal_code, state, latitude, longitude, place_name)
        for postal_code, (state, latitude, longitude, place_name) in sorted(zips.items())
    ]
    with gzip.open(target, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["zip", "state", "latitude", "longitude", "place_name"])
        writer.writerows(rows)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", default="fuel-prices-for-be-assessment.csv")
    parser.add_argument("--geonames", help="Path to GeoNames US.txt (downloaded if omitted)")
    parser.add_argument("--download-dir", default="data/_downloads")
    parser.add_argument("--out-dir", default="data")
    parser.add_argument(
        "--price-aggregation", choices=["median", "min", "mean"], default="median"
    )
    args = parser.parse_args()

    download_dir = Path(args.download_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.geonames:
        us_txt = Path(args.geonames)
    else:
        zip_path = download(
            "https://download.geonames.org/export/dump/US.zip",
            download_dir / "US.zip",
        )
        us_txt = extract_zip(zip_path, "US.txt", download_dir / "US.txt")

    zip_zip_path = download(
        "https://download.geonames.org/export/zip/US.zip",
        download_dir / "US_zips.zip",
    )
    us_zip_txt = extract_zip(zip_zip_path, "US.txt", download_dir / "US_zips.txt")

    print("loading GeoNames places ...")
    station_places = load_station_places(us_txt)
    runtime_places = load_runtime_places(us_txt)
    place_count = write_places(runtime_places, out_dir / "us_places.csv.gz")

    print("loading GeoNames ZIP codes ...")
    zips = load_zips(us_zip_txt)
    zip_count = write_zips(zips, out_dir / "us_zips.csv.gz")

    grouped: dict[str, list[dict]] = defaultdict(list)
    with open(args.csv, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            state = row["State"].strip().upper()
            if state not in US_STATES:
                continue
            grouped[row["OPIS Truckstop ID"].strip()].append(row)

    station_rows = []
    unmatched: list[dict] = []
    source_counts: Counter[str] = Counter()

    def aggregate(prices: list[float]) -> float:
        if args.price_aggregation == "min":
            return min(prices)
        if args.price_aggregation == "mean":
            return sum(prices) / len(prices)
        return statistics.median(prices)

    for opis_id, rows in grouped.items():
        prices = [float(row["Retail Price"]) for row in rows]
        price = aggregate(prices)
        canonical = Counter(
            (row["Truckstop Name"].strip(), row["Address"].strip(), row["City"].strip(), row["State"].strip().upper())
            for row in rows
        ).most_common(1)[0][0]
        name, address, city, state = canonical
        key = (normalize(city), state)
        found = station_places.get(key)
        source = "geonames"
        if found is None:
            override = MANUAL_OVERRIDES.get(key)
            if override is not None:
                latitude, longitude = override
                source = "manual"
            else:
                unmatched.append(
                    {
                        "opis_id": opis_id,
                        "name": name,
                        "city": city,
                        "state": state,
                        "normalized_city": key[0],
                    }
                )
                continue
        else:
            latitude, longitude = found[0], found[1]

        source_counts[source] += 1
        station_rows.append(
            {
                "opis_id": opis_id,
                "name": name,
                "address": address,
                "city": city,
                "state": state,
                "price_per_gallon": f"{price:.8f}",
                "latitude": f"{latitude:.7f}",
                "longitude": f"{longitude:.7f}",
                "geocode_source": source,
            }
        )

    station_rows.sort(key=lambda row: (row["state"], row["city"], row["name"]))
    with gzip.open(out_dir / "stations_us.csv.gz", "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "opis_id",
                "name",
                "address",
                "city",
                "state",
                "price_per_gallon",
                "latitude",
                "longitude",
                "geocode_source",
            ],
        )
        writer.writeheader()
        writer.writerows(station_rows)

    report = {
        "source_csv_rows_us": sum(len(rows) for rows in grouped.values()),
        "unique_stations": len(station_rows),
        "unmatched": unmatched,
        "geocode_sources": dict(source_counts),
        "places_index_rows": place_count,
        "zip_index_rows": zip_count,
        "price_aggregation": args.price_aggregation,
        "price_min": min(float(row["price_per_gallon"]) for row in station_rows),
        "price_max": max(float(row["price_per_gallon"]) for row in station_rows),
    }
    (out_dir / "geocode_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({k: v for k, v in report.items() if k != "unmatched"}, indent=2))
    if unmatched:
        print(f"WARNING: {len(unmatched)} stations could not be geocoded")
        for item in unmatched[:20]:
            print("  ", item)


if __name__ == "__main__":
    main()
