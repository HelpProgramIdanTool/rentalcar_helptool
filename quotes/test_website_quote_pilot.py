from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from bookings.models import Booking
from customers.models import Customer
from partners.models import PortalConfiguration
from suppliers import test_recurring_prices as starting_data
from suppliers.models import Supplier, SupplierExtra, SupplierExtraRate, VehicleGroup, VehicleRate, WebsiteVehicleCategory, WebsiteVehicleGroup
from .models import Quote, QuoteOption


class WebsiteQuotePilotTests(TestCase):
    def setUp(self):
        self.enterContext(patch('quotes.website_quote_pilot.timezone.localdate', return_value=date(2026, 12, 18)))
        starting_data.RecurringQuoteTests.setUp(self)
        self.user = get_user_model().objects.create_user(username='pilot-operator', is_staff=True)
        self.client.force_login(self.user)
        self.url = reverse('quotes:website_quote_pilot')
        self.data = {
            'pickup_city': 'Kraków', 'pickup_service': 'AIRPORT',
            'pickup_date': '2027-04-19', 'pickup_time': '08:00',
            'return_city': 'Kraków', 'return_service': 'AIRPORT',
            'return_date': '2027-04-28', 'return_time': '19:00',
            'categories': ['midsize-suv'], 'passengers': 3, 'driver_count': 1,
            'driver_profile': 'standard', 'cross_border_requested': 'on',
            'transmission': 'AUTOMATIC',
        }
        self.category = WebsiteVehicleCategory.objects.get(code='midsize-suv')
        self.category.name_en = 'TEST midsize SUV'
        self.category.name_he = 'TEST רכב בינוני'
        self.category.save(update_fields=['name_en', 'name_he'])
        self.group.seats = 5
        self.group.transmission = 'AUTOMATIC'
        self.group.deposit_amount = 500
        self.group.save()
        self.membership = WebsiteVehicleGroup.objects.create(category=self.category, vehicle_group=self.group)
        self.add_extra('CROSS_BORDER', 50)
        self.add_extra('AIRPORT_FEE', 25, mandatory=True)

    def add_extra(self, code, amount, *, mandatory=False):
        extra = SupplierExtra.objects.create(
            supplier=self.supplier, extra_code=code, name=f'TEST-{code}', is_mandatory=mandatory,
        )
        SupplierExtraRate.objects.create(
            extra=extra, amount_gross=amount, calculation_type='FIXED', valid_from=date(2026, 1, 1),
        )
        return extra

    def test_requires_an_employee_login_and_is_not_cacheable(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user(username='regular-user'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('noindex', response.headers['X-Robots-Tag'])

    def test_krakow_example_matches_operator_calculator_without_creating_records(self):
        before = (Quote.objects.count(), QuoteOption.objects.count(), Customer.objects.count(), Booking.all_objects.count())
        response = self.client.post(f'{self.url}?lang=en', self.data)
        result, = response.context['results']
        self.assertEqual(response.context['days'], 10)
        self.assertEqual(result['base'], Decimal(1000))
        self.assertEqual(result['total'], Decimal(1075))
        self.assertEqual(result['deposit_amount'], Decimal(500))
        self.assertContains(response, '1075.00 PLN')
        self.assertContains(response, '500.00 PLN')
        self.assertContains(response, 'Cross-border permission and cover')
        self.assertContains(response, 'Airport service')
        self.assertContains(response, 'TEST midsize SUV')
        self.assertContains(response, '<html lang="en" dir="ltr">')
        operator = self.client.post(reverse('quotes:preview_prices'), {
            **self.data, 'suppliers': [self.supplier.pk],
            'pickup_date': '19-04-2027', 'return_date': '28-04-2027',
        }).json()
        self.assertEqual(Decimal(operator['prices'][str(self.group.pk)]['total']), result['total'])
        self.assertEqual(before, (Quote.objects.count(), QuoteOption.objects.count(), Customer.objects.count(), Booking.all_objects.count()))
        self.assertFalse(mail.outbox)

    def test_hebrew_example_uses_catalogue_labels_and_illustrations(self):
        response = self.client.get(f'{self.url}?lang=he&example=krakow')
        self.assertContains(response, '<html lang="he" dir="rtl">')
        self.assertContains(response, 'TEST רכב בינוני')
        self.assertContains(response, 'value="2027-04-19"')
        for shape in ('compact', 'sedan', 'estate', 'suv', 'minivan', 'minibus'):
            self.assertContains(response, f'shape-{shape}')
        self.assertNotContains(response, '1075.00 PLN')

    def test_missing_cross_border_or_required_price_hides_that_option(self):
        for code in ('CROSS_BORDER', 'AIRPORT_FEE'):
            with self.subTest(extra=code):
                rate = SupplierExtraRate.objects.get(extra__supplier=self.supplier, extra__extra_code=code)
                rate.is_active = False
                rate.save(update_fields=['is_active'])
                response = self.client.post(f'{self.url}?lang=en', self.data)
                self.assertEqual(response.context['results'], [])
                self.assertContains(response, "couldn’t find a complete price")
                rate.is_active = True
                rate.save(update_fields=['is_active'])

    def test_hybrid_capacity_transmission_and_visibility_use_the_approved_group(self):
        response = self.client.post(self.url, {**self.data, 'hybrid_only': 'on'})
        self.assertEqual(response.context['results'], [])
        self.group.fuel_type_note = 'Hybrid'
        self.group.save(update_fields=['fuel_type_note'])
        response = self.client.post(self.url, {**self.data, 'hybrid_only': 'on'})
        self.assertEqual(len(response.context['results']), 1)

        self.membership.seats = 2
        self.membership.save(update_fields=['seats'])
        self.assertEqual(self.client.post(self.url, self.data).context['results'], [])
        self.membership.seats = 5
        self.membership.transmission = 'MANUAL'
        self.membership.save(update_fields=['seats', 'transmission'])
        self.assertEqual(self.client.post(self.url, self.data).context['results'], [])
        manual = {**self.data, 'transmission': 'MANUAL'}
        self.assertEqual(len(self.client.post(self.url, manual).context['results']), 1)
        self.membership.hidden = True
        self.membership.save(update_fields=['hidden'])
        self.assertEqual(self.client.post(self.url, manual).context['results'], [])

    def test_driver_exception_and_earlier_return_cannot_show_a_price(self):
        response = self.client.post(f'{self.url}?lang=en', {**self.data, 'driver_profile': 'review'})
        self.assertContains(response, 'licence experience in months')
        self.assertEqual(response.context['results'], [])
        response = self.client.post(self.url, {**self.data, 'return_date': self.data['pickup_date'], 'return_time': '07:30'})
        self.assertIn('return_date', response.context['form'].errors)
        self.assertEqual(response.context['results'], [])

    def test_one_supplier_without_a_rate_leaves_the_other_price_visible(self):
        other_supplier = Supplier.objects.create(supplier_code='TEST-NO-RATES', supplier_name='Test without rates')
        other = VehicleGroup.objects.create(
            supplier=other_supplier, group_code='NO-RATE', group_name='Test without a rate',
            transmission='AUTOMATIC',
        )
        self.comparison.vehicle_groups.add(other)
        WebsiteVehicleGroup.objects.create(category=self.category, vehicle_group=other)
        response = self.client.post(self.url, self.data)
        result, = response.context['results']
        self.assertEqual(result['group'], self.group)
        VehicleRate.objects.filter(vehicle_group=self.group).update(is_active=False)
        self.assertEqual(self.client.post(self.url, self.data).context['results'], [])

    def test_child_seat_guide_uses_the_selected_company_and_is_staff_only(self):
        self.add_extra('CHILD_SEAT', 15)
        config = PortalConfiguration.objects.first()
        config.content['child_seat_guides'][self.supplier.supplier_code] = [
            'Test Repeat', 'private:test-seat.pdf', 'child-seats.pdf',
        ]
        config.save(update_fields=['content'])
        pdf = b'%PDF-1.4\n'
        with TemporaryDirectory() as temp_dir, self.settings(MEDIA_ROOT=temp_dir):
            folder = Path(temp_dir, 'customer-guides')
            folder.mkdir()
            (folder / 'test-seat.pdf').write_bytes(pdf)
            guide_url = reverse('quotes:website_quote_pilot_seat_guide', args=[self.supplier.supplier_code])
            self.assertNotContains(self.client.post(self.url, self.data), guide_url)
            response = self.client.post(self.url, {**self.data, 'child_seat_quantity': 1})
            self.assertContains(response, guide_url)
            self.assertContains(response, '1090.00 PLN')
            guide = self.client.get(guide_url)
            self.assertEqual(guide.headers['Content-Type'], 'application/pdf')
            self.assertEqual(b''.join(guide.streaming_content), pdf)
            guide.close()
            self.client.logout()
            self.assertEqual(self.client.get(guide_url).status_code, 302)
