import base64
import json
import zlib
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from suppliers.kaizen_price_list import read_comfort_workbook, apply_price_list, validate_payload
from suppliers.models import Supplier


class Command(BaseCommand):
    help = 'Preview a new Kaizen Comfort version; --apply explicitly saves it.'

    def add_arguments(self, parser):
        parser.add_argument('source', nargs='?')
        parser.add_argument('--payload', help='Compressed private JSON, for server transfer')
        parser.add_argument('--supplier-id', type=int)
        parser.add_argument('--price-list-version', required=True)
        parser.add_argument('--effective-from', type=date.fromisoformat, required=True)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        if bool(options['source']) == bool(options['payload']):
            raise CommandError('Provide exactly one source workbook or payload')
        payload = (json.loads(zlib.decompress(base64.b64decode(options['payload'])))
            if options['payload'] else read_comfort_workbook(Path(options['source'])))
        validate_payload(payload)
        supplier = (Supplier.objects.get(pk=options['supplier_id']) if options['supplier_id']
            else Supplier.objects.get(supplier_name__iexact='Kaizen Rent'))
        for sheet, seasons in payload['sheets'].items():
            self.stdout.write(f'{sheet}: {sum(r["available"] for r in seasons["low"])} available groups; Comfort only')
        self.stdout.write(f'High season: {payload["high_start"]} — {payload["high_end"]}')
        if not options['apply']:
            self.stdout.write('Preview only; nothing saved')
            return
        results = apply_price_list(payload, supplier=supplier, version=options['price_list_version'],
            effective_from=options['effective_from'], source_file=Path(options['source']).name if options['source'] else 'Private owner-supplied workbook')
        for price_list, count in results:
            self.stdout.write(self.style.SUCCESS(f'{price_list.version}: {count} rates saved'))
