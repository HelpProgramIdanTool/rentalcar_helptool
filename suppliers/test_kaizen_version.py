from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management.base import CommandError
from django.forms import ValidationError
from django.test import SimpleTestCase, TestCase
from suppliers.kaizen_price_list import read_comfort_workbook, apply_price_list
from suppliers.models import Supplier, VehicleGroup, VehicleRate, PriceList, VehicleComparisonClass
from bookings.tariff_protection import within_guarantee, protected_booking_tariff, protected_quote_tariff


class ComfortParserTests(SimpleTestCase):
    def test_management_command_accepts_tariff_version_without_conflicting_with_django(self):
        from suppliers.management.commands.import_kaizen_price_list import Command
        parser = Command().create_parser('manage.py', 'import_kaizen_price_list')
        args = parser.parse_args(['invented.xlsx', '--price-list-version', 'TEST',
            '--effective-from', '2026-12-04'])
        self.assertEqual(args.price_list_version, 'TEST')
        self.assertEqual(args.effective_from, date(2026,12,4))

    def test_sections_are_found_after_rows_move_and_uninsured_rates_are_ignored(self):
        def row(*values):
            return list(values) + [None] * (10-len(values))
        rows = [row('HIGH SEASON WITH COMFORT PACKAGE'), row('TEST', 'EDAR', 'EXAMPLE', 'Test Car - 10', 100,100,100,100,100,500),
                row('HIGH SEASON WITH NO COMFORT PACKAGE'), row('TEST', 'EDAR', 'EXAMPLE', 'Test Car', 5,5,5,5,5,2000),
                row('LOW SEASON WITH COMFORT PACKAGE'), row('TEST', 'EDAR', 'EXAMPLE', 'Test Car - 10', 50,50,50,50,50,500)]
        sheet = SimpleNamespace(iter_rows=lambda **kwargs: iter(rows))
        class Workbook(dict):
            def close(self): pass
        workbook = Workbook(Idan=sheet, Subagents=sheet, Dates={'B1': SimpleNamespace(value='2027-06-24 - 2027-08-21')})
        with patch('suppliers.kaizen_price_list.load_workbook', return_value=workbook):
            result = read_comfort_workbook(Path('invented.xlsx'))
        self.assertEqual(result['sheets']['Idan']['high'][0]['prices'], [100]*5)
        self.assertEqual(result['sheets']['Subagents']['low'][0]['prices'], [50]*5)

    def test_guarantee_includes_tenth_day_but_does_not_restart(self):
        issued = datetime(2026,12,1,tzinfo=timezone.utc)
        self.assertTrue(within_guarantee(issued, issued + timedelta(days=10), 10))
        self.assertFalse(within_guarantee(issued, issued + timedelta(days=10,seconds=1), 10))


class KaizenVersionTests(TestCase):
    def test_legacy_tariff_uses_warsaw_date_and_dedicated_subagent_prices(self):
        self.supplier.customer_conditions = {'preserve_booking_tariff': True}
        self.supplier.subagent_pricing_method = Supplier.SubagentPricingMethod.DEDICATED
        booking = SimpleNamespace(supplier_id=self.supplier.pk, vehicle_rate_id=None,
            price_list_version_snapshot='', sub_agent_id=1, currency='PLN',
            created_at=datetime(2026, 5, 1, 22, 30, tzinfo=timezone.utc))
        price_fields = dict(supplier=self.supplier, name='TEST SUBAGENT', audience=PriceList.Audience.SUBAGENT)
        expected = PriceList.objects.create(**price_fields, version='MAY-02',
            effective_from=date(2026, 5, 2), status=PriceList.Status.ARCHIVED)
        PriceList.objects.create(**price_fields, version='DRAFT',
            effective_from=date(2026, 5, 2), status=PriceList.Status.DRAFT)
        PriceList.objects.create(**price_fields, version='MAY-03',
            effective_from=date(2026, 5, 3), status=PriceList.Status.ACTIVE)

        self.assertEqual(protected_booking_tariff(booking, self.supplier), expected.pk)
        booking.sub_agent_id = None
        self.assertEqual(protected_booking_tariff(booking, self.supplier), self.old.pk)

    def test_legacy_tariff_reports_missing_or_ambiguous_history(self):
        self.supplier.customer_conditions = {'preserve_booking_tariff': True}
        booking = SimpleNamespace(supplier_id=self.supplier.pk, vehicle_rate_id=None,
            price_list_version_snapshot='', sub_agent_id=None, currency='PLN',
            created_at=datetime(2026, 5, 1, 10, tzinfo=timezone.utc))
        self.old.effective_to = date(2026, 4, 30)
        self.old.repeat_annually = False
        self.old.save(update_fields=['effective_to', 'repeat_annually'])
        with self.assertRaisesMessage(ValidationError, 'нет прайса на дату заказа 01.05.2026'):
            protected_booking_tariff(booking, self.supplier)

        for version in ('TEST-A', 'TEST-B'):
            PriceList.objects.create(supplier=self.supplier, name=version, version=version,
                effective_from=date(2026, 5, 1), status=PriceList.Status.ARCHIVED)
        with self.assertRaisesMessage(ValidationError, 'несколько подходящих прайсов'):
            protected_booking_tariff(booking, self.supplier)

    def test_pickup_season_and_archived_tariff_survive_new_version(self):
        from customers.models import Customer
        from quotes.models import Quote
        from quotes.services import calculate_quote_options
        from suppliers.management.commands.import_vehicle_rates import upsert_ranges, upsert_season, upsert_rate
        group = VehicleGroup.objects.create(supplier=self.supplier,group_code='EDAR')
        comparison = VehicleComparisonClass.objects.create(code='TEST',name='TEST')
        comparison.vehicle_groups.add(group)
        band, = upsert_ranges(self.old,[('ALL','ALL',1,None)])
        season = upsert_season(self.old,'ALL','TEST',date(2026,1,1),None)
        old_rate = upsert_rate(season,group,band,40)
        apply_price_list(self.payload,supplier=self.supplier,version='NEW',effective_from=date(2026,12,4),source_file='invented.xlsx')
        quote = Quote.objects.create(customer=Customer.objects.create(first_name='TEST'),
            pickup_datetime=datetime(2027,6,23,10,tzinfo=timezone.utc),
            return_datetime=datetime(2027,6,26,10,tzinfo=timezone.utc))
        group.refresh_from_db()
        current = calculate_quote_options(quote,vehicle_group=group)[0]
        self.assertEqual(current['season'],'Low season')
        self.assertEqual(current['daily_rate'],100)
        quote.pickup_datetime += timedelta(days=1)
        self.assertEqual(calculate_quote_options(quote,vehicle_group=group)[0]['season'],'High season')
        for day, expected in ((21, 'High season'), (22, 'Low season')):
            quote.pickup_datetime = datetime(2027,8,day,10,tzinfo=timezone.utc)
            quote.return_datetime = quote.pickup_datetime + timedelta(days=3)
            self.assertEqual(calculate_quote_options(quote,vehicle_group=group)[0]['season'],expected)
        quote.protected_price_list_id = self.old.pk
        self.assertEqual(calculate_quote_options(quote,vehicle_group=group)[0]['vehicle_rate'].pk,old_rate.pk)
        self.assertEqual(calculate_quote_options(quote,vehicle_group=group)[0]['daily_rate'],40)
        now = datetime(2026,12,4,tzinfo=timezone.utc)
        source = SimpleNamespace(sent_at=now-timedelta(days=9), valid_until=None,
            validity_days=7, pickup_datetime=quote.pickup_datetime)
        option = SimpleNamespace(vehicle_group=group,quote=source,created_at=source.sent_at,
            calculation_snapshot={'vehicle_rate_id':old_rate.pk})
        self.assertEqual(protected_quote_tariff(option, now),self.old.pk)
        source.sent_at = now-timedelta(days=11)
        self.assertIsNone(protected_quote_tariff(option, now))
        # A resend must not start a fresh protected period.
        source.sent_at = now
        source.valid_until = now-timedelta(days=4)
        self.assertIsNone(protected_quote_tariff(option, now))

    def test_booking_register_selects_the_correct_audience(self):
        from bookings.models import Booking
        from customers.models import Customer
        from employees.models import SubAgent
        apply_price_list(self.payload,supplier=self.supplier,version='NEW',effective_from=date(2026,12,4),source_file='invented.xlsx')
        self.supplier.subagent_pricing_method = 'DEDICATED'
        self.supplier.save(update_fields=['subagent_pricing_method'])
        group = VehicleGroup.objects.get(supplier=self.supplier,group_code='EDAR')
        customer = Customer.objects.create(first_name='TEST')
        for subagent, expected in ((None,100),(SubAgent.objects.create(name='TEST',code_prefix='TEST'),120)):
            booking = Booking.objects.create(customer=customer,supplier=self.supplier,vehicle_group=group,
                sub_agent=subagent,pickup_datetime=datetime(2027,2,1,10,tzinfo=timezone.utc),
                return_datetime=datetime(2027,2,4,10,tzinfo=timezone.utc))
            self.assertEqual(booking.vehicle_daily_rate_gross_snapshot,expected)
    def setUp(self):
        self.supplier = Supplier.objects.create(supplier_code='TEST',supplier_name='TEST-SUPPLIER')
        self.old = PriceList.objects.create(supplier=self.supplier,name='TEST',version='OLD',effective_from=date(2026,1,1),status='ACTIVE')
        record = {'code':'EDAR','name':'TEST GROUP','fleet':'Toyota TEST-MODEL - 10',
            'prices':[100]*5,'deposit':500,'available':True}
        disabled = {**record,'code':'PFAR','available':False,'prices':[],'fleet':'BRAK AUT'}
        self.payload = {'high_start':'2027-06-24','high_end':'2027-08-21',
            'sheets':{name:{season:deepcopy([record,disabled]) for season in ('low','high')} for name in ('Idan','Subagents')}}
        self.payload['sheets']['Subagents']['low'][0]['prices'] = [120]*5

    def test_new_version_archives_old_without_overwriting_and_disables_empty_groups(self):
        results = apply_price_list(self.payload,supplier=self.supplier,version='NEW',effective_from=date(2026,12,4),source_file='invented.xlsx')
        self.old.refresh_from_db()
        self.assertEqual(self.old.status,'ARCHIVED')
        self.assertEqual([count for price,count in results],[10,10])
        self.assertEqual(VehicleRate.objects.get(season__price_list=results[1][0],season__season_code='LOW',day_range__days_from=1).daily_rate_gross,120)
        self.assertFalse(VehicleGroup.objects.get(supplier=self.supplier,group_code='PFAR').is_active)
        group = VehicleGroup.objects.get(supplier=self.supplier,group_code='EDAR')
        self.assertEqual(group.models.get(is_active=True).model,'TEST-MODEL')
        self.supplier.refresh_from_db()
        booking = SimpleNamespace(supplier_id=self.supplier.pk,vehicle_rate_id=None,price_list_version_snapshot='OLD')
        self.assertEqual(protected_booking_tariff(booking,self.supplier),self.old.pk)
        with self.assertRaises(CommandError):
            apply_price_list(self.payload,supplier=self.supplier,version='NEW',effective_from=date(2026,12,4),source_file='invented.xlsx')
