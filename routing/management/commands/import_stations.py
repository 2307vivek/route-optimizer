from __future__ import annotations

import csv
import gzip
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation


class Command(BaseCommand):
    help = "Import the pre-geocoded US fuel station fixture into PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            default=str(settings.STATION_DATA_FILE),
            help="Path to stations_us.csv.gz",
        )
        parser.add_argument(
            "--replace",
            action="store_true",
            help="Delete existing stations before importing.",
        )

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(
                f"Station fixture not found: {path}. "
                "Run scripts/build_station_data.py first."
            )

        rows = []
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rows.append(
                    FuelStation(
                        opis_id=int(row["opis_id"]),
                        name=row["name"][:255],
                        address=row["address"][:255],
                        city=row["city"][:120],
                        state=row["state"][:2],
                        price_per_gallon=Decimal(row["price_per_gallon"]),
                        latitude=float(row["latitude"]),
                        longitude=float(row["longitude"]),
                        geocode_source=row["geocode_source"][:40],
                    )
                )

        with transaction.atomic():
            if options["replace"]:
                FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(
                rows,
                batch_size=1000,
                update_conflicts=True,
                unique_fields=["opis_id"],
                update_fields=[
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

        total = FuelStation.objects.count()
        self.stdout.write(
            self.style.SUCCESS(f"Imported {len(rows)} rows. FuelStation count: {total}")
        )
