import base64
import json
from datetime import datetime
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, SimpleTestCase

from suppliers.models import (Supplier, SupplierExtra, SupplierExtraRate, RentalCountry,
                              OfferCity, CityServiceRule, CountryServiceRule)
from .services import _city_service_requests, _extra_price


class HandoverMoneyTests(SimpleTestCase):
    def test_per_event_price_does_not_depend_on_rental_length(self):
        rate = SimpleNamespace(calculation_type='PER_UNIT', amount_gross=Decimal(100),
                               formula_config={}, minimum_amount_gross=None, maximum_amount_gross=None)
        for days in (1, 5, 20):
            self.assertEqual(_extra_price(rate, days, Decimal(1)), Decimal(100))
            self.assertEqual(_extra_price(rate, days, Decimal(2)), Decimal(200))


class HandoverRuleTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(supplier_code='TEST-HANDOVER', supplier_name='TEST HANDOVER')
        self.country, _ = RentalCountry.objects.update_or_create(code='NL', defaults={'name':'Netherlands', 'aliases':['Holland']})
        self.extra = SupplierExtra.objects.create(supplier=self.supplier, extra_code='TEST-HANDOVER', name='TEST FEE')
        self.rate = SupplierExtraRate.objects.create(extra=self.extra, amount_gross=100,
            calculation_type='PER_UNIT', valid_from='2026-01-01')
        CountryServiceRule.objects.create(country=self.country, supplier=self.supplier, extra=self.extra)
        self.quote = SimpleNamespace(pickup_city='TEST CITY, Netherlands', return_city='TEST OTHER, NL',
            pickup_datetime=datetime(2026, 12, 4, 10, tzinfo=ZoneInfo('Europe/Warsaw')),
            return_datetime=datetime(2026, 12, 9, 10, tzinfo=ZoneInfo('Europe/Warsaw')), rental_days=5)

    def requests(self):
        return _city_service_requests(self.quote, self.supplier, route={'local_sides':set()})

    def test_country_price_charges_each_event_not_each_rental_day(self):
        requests, sides, missing = self.requests()
        self.assertEqual(missing, [])
        self.assertEqual(sides, {'pickup', 'return'})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['quantity'], Decimal(2))
        self.assertEqual(_extra_price(self.rate, 5, Decimal(2)), Decimal(200))
        self.quote.return_city = 'Kraków'
        self.assertEqual(self.requests()[0][0]['quantity'], Decimal(1))

    def test_explicit_city_rule_overrides_country_including_prohibited_operation(self):
        city = OfferCity.objects.create(name='TEST CITY', label='TEST CITY', country='Netherlands')
        CityServiceRule.objects.create(city=city, supplier=self.supplier, supports_pickup=False)
        self.quote.pickup_city = city.name
        requests, sides, missing = self.requests()
        self.assertEqual(sides, {'return'})
        self.assertEqual(len(missing), 1)

    def test_unknown_foreign_city_without_confirmed_tariff_is_not_free(self):
        CountryServiceRule.objects.all().delete()
        self.assertEqual(len(self.requests()[2]), 2)

    def test_expired_tariff_is_not_used(self):
        self.rate.valid_to = '2026-12-01'
        self.rate.save()
        self.assertEqual(len(self.requests()[2]), 2)

    def test_private_configuration_preview_apply_and_repeat(self):
        data = {'supplier':self.supplier.supplier_name, 'valid_from':'2026-12-01', 'destinations':[
            {'country':{'code':'NL', 'name':'Netherlands'}, 'amount':'300',
             'name_en':'TEST COUNTRY FEE', 'name_he':'TEST-HE'},
            {'country':{'code':'NL', 'name':'Netherlands'}, 'city':'TEST NEW CITY', 'amount':'200',
             'name_en':'TEST CITY FEE', 'name_he':'TEST-CITY-HE'}]}
        encoded = base64.b64encode(json.dumps(data).encode()).decode()
        call_command('configure_handover_rates', data_base64=encoded, stdout=StringIO())
        self.assertFalse(OfferCity.objects.filter(name='TEST NEW CITY').exists())
        for _ in range(2):
            call_command('configure_handover_rates', data_base64=encoded, apply=True, stdout=StringIO())
        self.assertEqual(CityServiceRule.objects.filter(supplier=self.supplier).count(), 1)
        rule = CountryServiceRule.objects.get(supplier=self.supplier)
        self.assertEqual(rule.extra.rates.get().amount_gross, Decimal(300))
        self.assertEqual(rule.extra.rates.get().calculation_type, 'PER_UNIT')
        data['destinations'][0]['amount'] = '700'
        data['destinations'][1]['amount'] = '-1'
        with self.assertRaises(CommandError):
            call_command('configure_handover_rates', data_base64=base64.b64encode(json.dumps(data).encode()).decode(), apply=True, stdout=StringIO())
        self.assertEqual(rule.extra.rates.get().amount_gross, Decimal(300))
