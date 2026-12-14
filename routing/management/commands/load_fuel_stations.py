"""
Load the OPIS fuel price CSV into the database, geocoding each station offline.

    python manage.py load_fuel_stations [--csv path/to/file.csv]

* Rows outside the 50 states + DC (Canadian provinces) are skipped.
* Duplicate OPIS IDs are merged, keeping the cheapest price.
* Coordinates come from the bundled US ZIP gazetteer (town centroid) — no API calls.
"""

import csv
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation
from routing.services import station_index
from routing.services.geocoding import US_STATE_CODES, lookup_city


class Command(BaseCommand):
    help = "Import fuel prices CSV and geocode stations (offline)."

    def add_arguments(self, parser):
        parser.add_argument("--csv", type=Path, default=settings.FUEL_ROUTE["FUEL_PRICES_CSV"])

    def handle(self, *args, **opts):
        path: Path = opts["csv"]
        if not path.exists():
            raise CommandError(f"CSV not found: {path}")

        best: dict[int, dict] = {}
        skipped_non_us = 0
        with path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                row = {k.strip(): (v or "").strip() for k, v in row.items()}
                state = row["State"].upper()
                if state not in US_STATE_CODES:
                    skipped_non_us += 1
                    continue
                opis_id = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"])
                if opis_id not in best or price < best[opis_id]["price"]:
                    best[opis_id] = {**row, "State": state, "price": price}

        stations, unmatched = [], []
        for opis_id, row in best.items():
            hit = lookup_city(row["City"], row["State"])
            if not hit:
                unmatched.append(f"{row['City']}, {row['State']}")
                continue
            lat, lon, _ = hit
            stations.append(
                FuelStation(
                    opis_id=opis_id,
                    name=row["Truckstop Name"],
                    address=row["Address"],
                    city=row["City"].title(),
                    state=row["State"],
                    rack_id=int(row["Rack ID"]) if row["Rack ID"].isdigit() else None,
                    retail_price=row["price"].quantize(Decimal("0.0001")),
                    latitude=lat,
                    longitude=lon,
                )
            )

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)
        station_index.reset()

        self.stdout.write(self.style.SUCCESS(
            f"Loaded {len(stations)} US stations "
            f"(merged duplicates, skipped {skipped_non_us} non-US rows, "
            f"{len(unmatched)} not geocoded)."
        ))
        if unmatched:
            self.stdout.write("Not geocoded: " + "; ".join(sorted(set(unmatched))[:50]))
