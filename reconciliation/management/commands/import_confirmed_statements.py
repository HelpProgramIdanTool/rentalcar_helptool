import base64
import json
import zlib
from django.core.management.base import BaseCommand
from reconciliation.confirmed_import import import_confirmed, validate_reports


class Command(BaseCommand):
    help = 'Transfer explicitly owner-reviewed and paid statements; preview by default.'

    def add_arguments(self, parser):
        parser.add_argument('--payload', required=True)
        parser.add_argument('--confirm-reviewed-and-paid', action='store_true')

    def handle(self, *args, **options):
        reports = json.loads(zlib.decompress(base64.b64decode(options['payload'])))
        validate_reports(reports)
        for report in reports:
            self.stdout.write(f'{report["supplier"]}: {report["month"]}, {len(report["lines"])} lines, net {report["net_total"]}')
        if not options['confirm_reviewed_and_paid']:
            self.stdout.write('Preview only; nothing saved')
            return
        for name, lines in import_confirmed(reports, actor='Owner-confirmed statement transfer', confirm_reviewed_and_paid=True):
            self.stdout.write(self.style.SUCCESS(f'{name}: {lines}; reviewed and payment confirmed'))
