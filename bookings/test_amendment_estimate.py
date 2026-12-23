from datetime import datetime, timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from quotes.models import QuoteTemplate
from suppliers.models import PriceDayRange, PriceList, PriceSeason, VehicleGroup, VehicleRate

from . import test_amendments
from .amendment_estimate import price_difference
from .amendments import current_snapshot
from .models import Booking, BookingAmendment


class DifferenceTests(SimpleTestCase):
    def test_surcharge_saving_and_incomparable_prices(self):
        for original, currency, new, expected in (
            (Decimal('300.00'), 'PLN', Decimal('420.00'), ('increase', Decimal('120.00'))),
            (Decimal('300.00'), 'PLN', Decimal('200.00'), ('saving', Decimal('100.00'))),
            (Decimal('300.00'), 'PLN', Decimal('300.00'), ('unchanged', Decimal('0.00'))),
            (Decimal('300.00'), 'EUR', Decimal('300.00'), ('unavailable', None)),
            (None, 'PLN', Decimal('300.00'), ('unavailable', None)),
        ):
            with self.subTest(original=original, currency=currency, new=new):
                self.assertEqual(price_difference(original, currency, new, 'PLN'), expected)


class AmendmentEstimateTests(TestCase):
    def setUp(self):
        test_amendments.AmendmentTests.setUp(self)
        self.supplier.minimum_driver_age = 18
        self.supplier.minimum_license_months = 0
        self.supplier.customer_conditions = {'driver_rules': {'version': 1}}
        self.supplier.save(update_fields=['minimum_driver_age', 'minimum_license_months', 'customer_conditions'])
        self.edit_url = self.url
        self.url = reverse('quotes:booking_amendment_estimate', args=[self.booking.pk])
        self.detail_url = reverse('quotes:booking_detail', args=[self.booking.pk])
        self.inputs = {name: self.data[name] for name in
                       ('vehicle_group', 'pickup_date', 'pickup_time', 'return_date', 'return_time')}
        self.inputs['preferred_language'] = 'Hebrew'

    def test_card_prefills_class_dates_time_and_booking_language(self):
        self.assertContains(self.client.get(self.detail_url), f'href="{self.url}"')
        response = self.client.get(self.url)
        expected = dict(vehicle_group=self.group.pk, pickup_time='10:00', return_time='10:00',
                        preferred_language='Hebrew')
        for name, value in expected.items():
            self.assertEqual(response.context['form'][name].value(), value)
        self.assertContains(response, 'value="01.10.2026"')
        self.assertContains(response, 'value="04.10.2026"')
        self.assertIsNone(response.context['result'])
        self.assertNotContains(response, 'data-copy-amendment hidden')

    def test_import_only_prefills_an_exact_unique_vehicle_class(self):
        self.group.group_name = 'TEST SUV'
        self.group.transmission = VehicleGroup.Transmission.MANUAL
        self.group.save(update_fields=['group_name', 'transmission'])
        label = 'TEST SUV MANUAL'
        Booking.objects.filter(pk=self.booking.pk).update(vehicle_group=None,
            source_quote_snapshot={**self.booking.source_quote_snapshot, 'historical_import': {'raw': {'D': label}}})
        response = self.client.get(self.url)
        self.assertContains(response, label)
        self.assertEqual(response.context['form']['vehicle_group'].value(), self.group.pk)
        other = VehicleGroup.objects.create(supplier=self.supplier, group_code='OTHER',
            group_name='TEST SUV', transmission=VehicleGroup.Transmission.MANUAL, rate_source_group=self.group)
        other.comparison_classes.set(self.group.comparison_classes.all())
        self.assertIsNone(self.client.get(self.url).context['form']['vehicle_group'].value())
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.vehicle_group)

    def test_change_class_and_dates_uses_archived_tariff_and_keeps_booking_read_only(self):
        self.supplier.customer_conditions = {**self.supplier.customer_conditions, 'preserve_booking_tariff': True}
        self.supplier.save(update_fields=['customer_conditions'])
        old_rate = self.booking.vehicle_rate
        old_list = old_rate.season.price_list
        old_list.status = PriceList.Status.ARCHIVED
        old_list.save(update_fields=['status'])
        alternative = VehicleGroup.objects.create(
            supplier=self.supplier, group_code='TEST-UPGRADE', group_name='TEST UPGRADE',
            customer_name_he='TEST-NAME-HE', deposit_amount=450,
        )
        alternative.comparison_classes.set(self.group.comparison_classes.all())
        rate = VehicleRate.objects.create(
            season=old_rate.season, day_range=old_rate.day_range, vehicle_group=alternative, daily_rate_gross=150,
        )
        latest = PriceList.objects.create(supplier=self.supplier, name='TEST NEW', version='LATEST',
            effective_from='2026-09-01', status='ACTIVE')
        season = PriceSeason.objects.create(price_list=latest, season_code='ALL', season_name='TEST',
            rental_date_from='2026-09-01')
        days = PriceDayRange.objects.create(price_list=latest, range_code='ALL', label='TEST', days_from=1)
        VehicleRate.objects.create(season=season, day_range=days, vehicle_group=self.group, daily_rate_gross=900)
        # Older imported orders have no saved rate or class to take as the default.
        Booking.objects.filter(pk=self.booking.pk).update(
            created_at=datetime(2026, 8, 1, 10, tzinfo=timezone.utc),
            vehicle_rate=None, vehicle_group=None, price_list_version_snapshot='',
        )
        self.booking.refresh_from_db()
        original = current_snapshot(self.booking)
        template = QuoteTemplate.objects.filter(language='Hebrew', is_active=True).first()
        template.presentation = {**template.presentation, 'amendment_reply': {
            'body': 'TEST-REPLY-HE $vehicle — $reference — $pickup — $return — $original — $total '
                    '— $comparison — $deposit',
            'increase': 'TEST-SURCHARGE-HE $difference',
        }}
        template.save(update_fields=['presentation'])

        payload = {**self.inputs, 'vehicle_group': alternative.pk, 'return_date': '2026-10-05'}
        response = self.client.post(self.url, {**payload, 'action': 'create', 'confirm_price': 'yes',
            'pickup_city': 'IGNORED', 'manual_adjustment_amount': '99999'},
            headers={'X-Amendment-Estimate': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'bookings/amendment_estimate_result.html')
        self.assertIsNotNone(response.context['result'], response.context['error_summary'])
        self.assertEqual(response.context['result']['vehicle_rate'], rate)
        self.assertEqual(response.context['result']['total'], Decimal('600.00'))
        self.assertEqual(response.context['difference'], Decimal('300.00'))
        self.assertEqual(response.context['result']['deposit_amount'], Decimal('450.00'))
        self.assertContains(response, 'TEST-REPLY-HE TEST-NAME-HE')
        self.assertContains(response, 'TEST-SURCHARGE-HE 300.00 PLN')
        self.assertContains(response, '01.10.2026 10:00')
        self.assertContains(response, '05.10.2026 10:00')
        self.assertContains(response, 'dir="rtl"')

        normal_edit = self.client.post(self.edit_url, {**self.data, **payload, 'driver_detail_mode': 'conditional'})
        self.assertIsNotNone(normal_edit.context['review_token'], normal_edit.context['form'].errors)
        self.assertEqual(normal_edit.context['result']['total'], response.context['result']['total'])
        self.booking.refresh_from_db()
        self.assertEqual(current_snapshot(self.booking), original)
        self.assertFalse(BookingAmendment.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_new_price_readout_uses_customer_language_and_saving(self):
        template = QuoteTemplate.objects.filter(language='English', is_active=True).first()
        template.presentation = {**template.presentation, 'amendment_reply': {
            'body': 'TEST-REPLY-EN $total $comparison $deposit',
            'saving': 'TEST-SAVING-EN $difference',
        }}
        template.save(update_fields=['presentation'])
        response = self.client.post(self.url, {**self.inputs, 'preferred_language': 'English',
            'return_date': '2026-10-03'})
        self.assertIsNotNone(response.context['result'], response.context['error_summary'])
        self.assertEqual(response.context['difference_kind'], 'saving')
        self.assertContains(response, 'TEST-REPLY-EN 200.00 PLN TEST-SAVING-EN 100.00 PLN 300.00 PLN')
        self.assertContains(response, 'dir="ltr"')

    def test_invalid_dates_and_another_supplier_have_no_copyable_result(self):
        _, foreign_group = test_amendments.AmendmentTests.second_supplier(self)
        for changes, invalid_field in (
            ({'return_date': '2026-09-30'}, 'return_date'),
            ({'vehicle_group': foreign_group.pk}, 'vehicle_group'),
        ):
            with self.subTest(changes=changes):
                response = self.client.post(self.url, {**self.inputs, **changes})
                self.assertIn(invalid_field, response.context['form'].errors)
                self.assertNotContains(response, 'data-copy-amendment hidden')

    def test_missing_original_tariff_does_not_quote_the_current_price(self):
        self.supplier.customer_conditions = {**self.supplier.customer_conditions, 'preserve_booking_tariff': True}
        self.supplier.save(update_fields=['customer_conditions'])
        Booking.objects.filter(pk=self.booking.pk).update(
            created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            vehicle_rate=None, price_list_version_snapshot='',
        )
        response = self.client.post(self.url, self.inputs)
        self.assertTrue(response.context['tariff_error'])
        self.assertIsNone(response.context['result'])
        self.assertNotContains(response, 'data-copy-amendment hidden')

    def test_unconfirmed_or_inaccessible_booking_cannot_be_priced(self):
        self.client.force_login(get_user_model().objects.create_user('other-operator'))
        self.assertEqual(self.client.post(self.url, self.inputs).status_code, 404)
        self.client.force_login(self.user)
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.CANCELLED)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertNotContains(self.client.get(self.detail_url), f'href="{self.url}"')

    def test_draft_amendment_is_not_used_as_confirmed_price(self):
        pending = BookingAmendment.objects.create(booking=self.booking, before={}, after={},
            messages=[{'status': 'DRAFT'}], created_by=self.user)
        response = self.client.post(self.url, self.inputs, headers={'X-Amendment-Estimate': '1'})
        self.assertEqual(response.context['pending'], pending)
        self.assertNotContains(response, 'data-copy-amendment hidden')
