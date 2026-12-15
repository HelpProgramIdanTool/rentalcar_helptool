"""Configure the public flow without exposing mail credentials."""
import json
from pathlib import Path
from urllib.parse import urlsplit
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from bookings.customer_submission_email import load_submission_copy
from quotes.models import CustomerBookingSettings


class Command(BaseCommand):
    help = 'Configure customer booking links, direct supplier sending and owner copy.'

    def add_arguments(self, parser):
        parser.add_argument('--base-url', required=True)
        parser.add_argument('--owner-email', default='')
        parser.add_argument('--enable', action='store_true')

    def handle(self, *args, **options):
        base = options['base_url'].rstrip('/')
        url = urlsplit(base)
        if (url.scheme != 'https' or not url.netloc or url.username or url.password
                or url.query or url.fragment or url.path not in ('', '/')):
            raise CommandError('Use the public HTTPS address of this program.')
        owner = options['owner_email'] or getattr(settings, 'DEFAULT_FROM_EMAIL', '')
        try:
            validate_email(owner)
        except ValidationError:
            raise CommandError('Set --owner-email to the address for copies and manual help.') from None
        if owner.endswith('.invalid'):
            raise CommandError('Set a real address for copies and manual help.')
        if options['enable'] and getattr(settings, 'WORK_MAIL_MODE', 'live') != 'live':
            raise CommandError('Work mail must already be in live mode; this command does not change it.')
        if options['enable'] and any(word in settings.MAILERS['default']['BACKEND'] for word in ('console', 'dummy')):
            raise CommandError('Configure real work mail before enabling public booking.')
        wording = json.loads((Path(__file__).resolve().parents[2] / 'customer_booking_copy.json').read_text(encoding='utf-8'))
        cfg = CustomerBookingSettings.objects.order_by('pk').first()
        if cfg is None:
            cfg = CustomerBookingSettings(submission_email_copy=load_submission_copy())
        cfg.public_base_url, cfg.owner_email, cfg.enabled = base, owner, options['enable']
        cfg.wording = {**wording, **cfg.wording}
        cfg.full_clean()
        cfg.save()
        self.stdout.write(self.style.SUCCESS('Customer booking configured; enabled=' + str(cfg.enabled)))
