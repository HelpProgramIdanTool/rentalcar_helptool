"""Import owner-approved private handover prices into editable configuration."""
import base64
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Max

from suppliers.models import (Supplier, SupplierExtra, SupplierExtraRate, OfferCity,
                              RentalCountry, CityServiceRule, CountryServiceRule)


class Command(BaseCommand):
    help = 'Preview private handover JSON (base64); --apply saves configuration, never orders.'

    def add_arguments(self, parser):
        parser.add_argument('--data-base64', required=True)
        parser.add_argument('--apply', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            data = json.loads(base64.b64decode(options['data_base64'], validate=True))
            valid_from = date.fromisoformat(data['valid_from'])
            supplier = Supplier.objects.get(supplier_name__iexact=data['supplier'])
            rows = data['destinations']
            if not rows:
                raise ValueError('No destinations')
            seen = set()
            for row in rows:
                amount = Decimal(str(row['amount']))
                if not amount.is_finite() or amount < 0 or amount >= Decimal('100000000') or amount != amount.quantize(Decimal('.01')):
                    raise ValueError('Invalid amount')
                code = row['country']['code']
                if len(code) != 2 or not code.isupper() or not code.isalpha() or code == 'PL':
                    raise ValueError('Invalid foreign country code')
                key = (code, row.get('city', ''))
                if key in seen:
                    raise ValueError('Duplicate destination')
                seen.add(key)
                country, _ = RentalCountry.objects.get_or_create(code=code, defaults={
                    'name': row['country']['name'], 'aliases': row['country'].get('aliases', [])})
                country.aliases = list(dict.fromkeys([*country.aliases, row['country']['name'],
                                                     *row['country'].get('aliases', [])]))
                country.save(update_fields=['aliases'])
                extra_code = ('HANDOVER_' + (row.get('city') or code)).upper().replace(' ', '_')
                if len(extra_code) > 40:
                    raise ValueError('Destination code too long')
                extra, _ = SupplierExtra.objects.update_or_create(supplier=supplier, extra_code=extra_code,
                    defaults={'name': row['name_en'], 'customer_name_he': row['name_he'],
                              'category': 'FOREIGN_HANDOVER', 'is_active': True})
                rate_code = 'OWNER_' + valid_from.strftime('%Y%m%d')
                priority = (extra.rates.exclude(rate_code=rate_code).aggregate(value=Max('priority'))['value'] or 0) + 1
                if priority > 32767:
                    raise ValueError('Review tariff priorities')
                SupplierExtraRate.objects.update_or_create(extra=extra, rate_code=rate_code, defaults={
                    'calculation_type': 'PER_UNIT', 'amount_gross': amount, 'currency': 'PLN',
                    'valid_from': valid_from, 'valid_to': None, 'priority': priority, 'is_active': True,
                    'note': 'Owner-approved price per pickup or return. Existing orders unchanged.'})
                values = {'extra': extra, 'supports_pickup': True, 'supports_return': True}
                if row.get('city'):
                    city, _ = OfferCity.objects.get_or_create(name=row['city'], defaults={
                        'label': row['city'], 'country': country.name, 'cross_border_required': True})
                    if city.country.casefold() not in {country.name.casefold(), country.code.casefold(),
                                                     *(a.casefold() for a in country.aliases)}:
                        raise ValueError('Existing city belongs to another country')
                    CityServiceRule.objects.update_or_create(city=city, supplier=supplier, defaults=values)
                else:
                    CountryServiceRule.objects.update_or_create(country=country, supplier=supplier, defaults=values)
                self.stdout.write(f'{row.get("city") or country.name}: {amount:.2f} PLN per pickup / per return')
                from quotes.models import QuoteTemplate
                for template in QuoteTemplate.objects.filter(language__in=['English', 'Polish', 'Russian']):
                    presentation = dict(template.presentation or {})
                    translations = dict(presentation.get('translations', {}))
                    translations[row['name_he']] = row.get('name_' + {'English':'en', 'Polish':'pl', 'Russian':'ru'}[template.language], row['name_en'])
                    presentation['translations'] = translations
                    template.presentation = presentation
                    template.save(update_fields=['presentation'])
        except (ValueError, KeyError, TypeError, InvalidOperation, Supplier.DoesNotExist, Supplier.MultipleObjectsReturned) as error:
            raise CommandError(f'Invalid handover configuration: {error}') from error
        if not options['apply']:
            transaction.set_rollback(True)
        self.stdout.write('APPLIED: configuration only; no orders changed or emails sent.' if options['apply'] else 'PREVIEW ONLY: no changes saved.')
