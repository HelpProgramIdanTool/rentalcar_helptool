import base64
import json
import zlib
from datetime import date
from pathlib import Path
from zipfile import BadZipFile

from django.core.management.base import BaseCommand, CommandError

from suppliers.carfree_price_list import (
    apply_carfree_prices,
    read_carfree_workbook,
    validate_carfree_prices,
)
from suppliers.models import Supplier


class Command(BaseCommand):
    help = "Preview a versioned Car Free price list. Use --apply to activate it."

    def add_arguments(self, parser):
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--workbook", type=Path)
        source.add_argument("--payload", help="Private data exported with --write-payload")
        parser.add_argument("--write-payload", type=Path)
        parser.add_argument("--price-list-version", required=True)
        parser.add_argument("--effective-from", type=date.fromisoformat, required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            if options["workbook"]:
                payload = read_carfree_workbook(options["workbook"])
            else:
                payload = json.loads(zlib.decompress(base64.b64decode(options["payload"], validate=True)))
            source_file = payload["source_file"]
        except (OSError, ValueError, TypeError, KeyError, zlib.error, BadZipFile) as error:
            raise CommandError(f"Cannot read the Car Free source: {error}") from error
        effective_from = options["effective_from"]
        seasons = validate_carfree_prices(payload, effective_from)
        for start, end, prices in seasons:
            count = sum(value is not None for daily, _ in prices.values() for value in daily)
            self.stdout.write(f"{start} to {end}: {count} daily rates")
        if options["write_payload"]:
            encoded = base64.b64encode(zlib.compress(json.dumps(payload).encode("utf-8")))
            options["write_payload"].write_text(encoded.decode("ascii"), encoding="ascii")
        if not options["apply"]:
            self.stdout.write("Preview only; nothing saved to the database.")
            return
        try:
            price_list, count = apply_carfree_prices(
                seasons,
                version=options["price_list_version"],
                effective_from=effective_from,
                source_file=source_file,
            )
        except Supplier.DoesNotExist as error:
            raise CommandError("Car Free supplier not found.") from error
        self.stdout.write(self.style.SUCCESS(f"{price_list.version}: {count} rates activated"))
