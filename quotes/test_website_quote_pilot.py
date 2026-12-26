import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from smtplib import SMTPException
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils.html import escape

from bookings.models import Booking, SupplierEmailDelivery
from customers.models import Customer
from suppliers import test_recurring_prices as starting_data
from suppliers.models import CityServiceRule, OfferCity, Supplier, SupplierExtra, SupplierExtraRate, VehicleGroup, VehicleModel, VehicleRate, WebsiteVehicleCategory, WebsiteVehicleGroup
from .customer_booking import secret
from .models import CustomerBookingLink, CustomerBookingSettings, Quote, QuoteOption, WebsiteQuoteSubmission
from .website_vehicle_catalogue import card_model_examples, display_model, model_photo


class WebsiteModelNamesTests(SimpleTestCase):
    def test_examples_collapse_spelling_and_case_variants_between_suppliers(self):
        examples = card_model_examples({
            1: [display_model('HYUINDAI I30'), 'Toyota Corolla'],
            2: [display_model('Hyundai i30'), 'Renault Megane'],
        }, [])
        self.assertEqual(examples, ['Hyundai i30', 'Toyota Corolla', 'Renault Megane'])

    def test_toyota_chr_spellings_use_the_same_name_and_photo(self):
        for spelling in ('Toyota C-HR', 'TOYOTA CHR', 'Toyota C‑HR', 'C HR'):
            with self.subTest(spelling=spelling):
                self.assertEqual(display_model(spelling), 'Toyota C-HR')
                self.assertEqual(model_photo(spelling)['key'], 'chr')


class WebsiteQuotePilotTests(TestCase):
    def setUp(self):
        self.enterContext(patch('quotes.website_quote_pilot.timezone.localdate', return_value=date(2026, 12, 18)))
        self.enterContext(patch('quotes.website_quote_pilot.timezone.now', return_value=datetime(2026, 12, 18, tzinfo=timezone.utc)))
        starting_data.RecurringQuoteTests.setUp(self)
        self.supplier.minimum_driver_age = 21
        self.supplier.minimum_license_months = 12
        self.supplier.save(update_fields=['minimum_driver_age', 'minimum_license_months'])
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
        VehicleModel.objects.create(vehicle_group=self.group, brand='Nissan', model='Qashqai')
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

    def test_small_suv_card_replaces_duplicate_chr_with_distinct_example(self):
        self.membership.category = WebsiteVehicleCategory.objects.get(code='small-suv')
        self.membership.save(update_fields=['category'])
        self.group.models.update(brand='Toyota', model='C-HR')
        VehicleModel.objects.create(vehicle_group=self.group, brand='Toyota', model='Yaris Cross', display_order=1)
        VehicleModel.objects.create(vehicle_group=self.group, brand='TOYOTA', model='CHR', display_order=2)

        for language in ('he', 'en'):
            with self.subTest(language=language):
                response = self.client.get(f'{self.url}?lang={language}')
                cards = [card for section in response.context['category_sections'] for card in section['cards']]
                small_suv = next(card for card in cards if card['code'] == 'small-suv')
                self.assertEqual(small_suv['examples'], ['Toyota C-HR', 'Toyota Yaris Cross', 'Nissan Juke'])
                self.assertEqual(small_suv['photo']['key'], 'chr')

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

    def test_normal_form_has_no_example_link_and_customers_cannot_load_sample_dates(self):
        for language in ('he', 'en'):
            response = self.client.get(f'{self.url}?lang={language}')
            self.assertNotContains(response, 'example=krakow')
            self.assertNotContains(response, response.context['copy']['example'])
            self.assertNotContains(response, 'value="19.04.2027"')
        # Exercise the shared form independently of the current staff-only access gate.
        self.client.force_login(get_user_model().objects.create_user(username='test-customer'))
        with patch('quotes.website_quote_pilot._pilot_only'):
            for language in ('he', 'en'):
                response = self.client.get(f'{self.url}?lang={language}&example=krakow')
                self.assertNotContains(response, 'example=krakow')
                self.assertNotContains(response, 'class="pilot-label"')
                self.assertFalse(response.context['example'])
                self.assertNotContains(response, 'value="19.04.2027"')

    def test_hebrew_example_uses_catalogue_labels_and_illustrations(self):
        response = self.client.get(f'{self.url}?lang=he&example=krakow')
        self.assertContains(response, '<html lang="he" dir="rtl">')
        self.assertContains(response, 'TEST רכב בינוני')
        self.assertContains(response, 'value="19.04.2027"')
        for photo in ('kodiaq', 'peugeot5008', 'superb', 'yaris', 'corolla', 'octavia-estate', 'qashqai', 'xc40', 'xc60', 'q7', 'lexus-nx', 'proace', 'd-max', 'transit'):
            self.assertContains(response, f'fleet-{photo}')
        self.assertContains(response, 'תמונה להמחשה')
        self.assertContains(response, 'בלי תוספות נסתרות')
        self.assertContains(response, 'value="special-m-passenger"')
        self.assertContains(response, 'value="special-n-cargo"')
        self.assertContains(response, 'data-stepper', count=4)
        self.assertNotContains(response, '1075.00 PLN')

    def test_group_selection_guidance_precedes_vehicle_choices_in_both_languages(self):
        for language in ('he', 'en'):
            with self.subTest(language=language):
                response = self.client.get(f'{self.url}?lang={language}')
                html = response.content.decode()
                before_choices, _ = html.split('<label class="category-card">', 1)
                for key in ('vehicles_intro', 'vehicle_images_notice', 'vehicle_models_notice', 'vehicle_group_notice'):
                    self.assertIn(escape(response.context['copy'][key]), before_choices)

    def test_same_day_short_year_and_slashes_in_public_form(self):
        self.client.logout()
        url = reverse('quotes:website_quote')
        data = {**self.data, 'pickup_date': '29/12/2026', 'pickup_time': '09:00',
                'return_date': '29/12/26', 'return_time': '21:00',
                'pickup_service': 'ADDRESS', 'return_service': 'ADDRESS'}
        for lang in ('he', 'en'):
            response = self.client.post(url + '?lang=' + lang, data)
            form = response.context['form']
            self.assertTrue(form.is_valid(), form.errors)
            for side in ('pickup', 'return'):
                self.assertEqual(form[side + '_date'].value(), '29.12.2026')
            self.assertEqual(response.context['days'], 1)
            bad = self.client.post(url + '?lang=' + lang, {**data, 'return_date': '31/02/27'})
            self.assertContains(bad, bad.context['copy']['invalid_date'])
        for hour in ('09:00', '08:30'):
            response = self.client.post(url, {**data, 'return_time': hour})
            self.assertIn('return_date', response.context['form'].errors)

    def test_calendar_and_half_hour_choices_keep_the_existing_city_keys(self):
        OfferCity.objects.update_or_create(name='Warszawa', defaults={'label': 'Варшава', 'country': 'Poland'})
        for language in ('he', 'en'):
            with self.subTest(language=language):
                response = self.client.get(f'{self.url}?lang={language}&example=krakow')
                form = response.context['form']
                self.assertEqual(dict(form.fields['pickup_city'].choices)['Warszawa'], 'Warsaw')
                self.assertNotContains(response, 'Варшава')
                self.assertContains(response, 'aria-controls="rental-calendar"', count=2)
                self.assertContains(response, 'id="rental-calendar"', count=1)
                self.assertNotContains(response, 'type="date"')
                for side in ('pickup', 'return'):
                    self.assertIn('readonly', str(form[side + '_date']))
                    self.assertIn('inputmode="none"', str(form[side + '_date']))
                self.assertEqual(len(form.fields['return_time'].choices), 49)
                self.assertContains(response, '<option value="23:30">23:30</option>', count=2)
        response = self.client.post(self.url, {**self.data, 'pickup_time': '08:15'})
        self.assertIn('pickup_time', response.context['form'].errors)
        self.assertFalse(response.context['results'])

    def test_premium_sizes_keep_the_previous_supplier_mapping_and_hybrids_first(self):
        from importlib import import_module
        from django.apps import apps
        from django.db import connection

        one = Supplier.objects.create(supplier_name='One Rent', supplier_code='TEST-ONE')
        premium = WebsiteVehicleCategory.objects.get(code='premium-suv')
        for code in ('RGAR', 'PFBD', 'LFBD'):
            group = VehicleGroup.objects.create(supplier=one, group_code=code, group_name=code)
            WebsiteVehicleGroup.objects.create(category=premium, vehicle_group=group)
        import_module('suppliers.migrations.0073_website_premium_suv_sizes').set_premium_sizes(apps, connection.schema_editor())
        self.assertEqual(dict(WebsiteVehicleGroup.objects.filter(category=premium).values_list(
            'vehicle_group__group_code', 'website_variant',
        )), {'RGAR': 'premium-small-suv', 'PFBD': 'premium-midsize-suv', 'LFBD': 'premium-large-suv'})
        response = self.client.get(f'{self.url}?lang=en')
        html = response.content.decode()
        self.assertLess(html.index('value="hybrid-premium-suv"'), html.index('value="premium-small-suv"'))
        for name in ('Škoda Kodiaq', 'Nissan X-Trail', 'Hyundai Tucson'):
            self.assertContains(response, f'<bdi>{name}</bdi>', html=True)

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
        hybrid = {**self.data, 'categories': ['hybrid-midsize-suv']}
        response = self.client.post(self.url, hybrid)
        self.assertEqual(response.context['results'], [])
        self.group.fuel_type_note = 'Hybrid'
        self.group.save(update_fields=['fuel_type_note'])
        response = self.client.post(self.url, hybrid)
        self.assertEqual(len(response.context['results']), 1)
        self.assertContains(response, 'היברידי')
        self.assertNotContains(response, 'name="hybrid_only"')
        self.assertEqual(self.client.post(self.url, self.data).context['results'], [])

        self.membership.seats = 2
        self.membership.save(update_fields=['seats'])
        self.assertEqual(self.client.post(self.url, hybrid).context['results'], [])
        self.membership.seats = 5
        self.membership.transmission = 'MANUAL'
        self.membership.save(update_fields=['seats', 'transmission'])
        self.assertEqual(self.client.post(self.url, hybrid).context['results'], [])
        manual = {**hybrid, 'transmission': 'MANUAL'}
        self.assertEqual(len(self.client.post(self.url, manual).context['results']), 1)
        self.membership.hidden = True
        self.membership.save(update_fields=['hidden'])
        self.assertEqual(self.client.post(self.url, manual).context['results'], [])

    def test_kaizen_fleet_overrides_apply_only_to_the_named_supplier(self):
        from importlib import import_module
        from django.apps import apps
        from django.db import connection

        kaizen, _ = Supplier.objects.get_or_create(supplier_name='Kaizen Rent', defaults={'supplier_code': 'TEST-K'})
        for code in ('CLAH', 'CFAH', 'IFMR', 'IFAR', 'IFAH', 'PFAH'):
            group = VehicleGroup.objects.create(supplier=kaizen, group_code=code, group_name=code)
            WebsiteVehicleGroup.objects.create(category=self.category, vehicle_group=group)
        large = VehicleGroup.objects.create(supplier=kaizen, group_code='FFAR', group_name='Test mixed fleet', fuel_type_note='Hybrid')
        large_membership = WebsiteVehicleGroup.objects.create(
            category=WebsiteVehicleCategory.objects.get(code='large-suv'), vehicle_group=large,
        )
        other = VehicleGroup.objects.create(supplier=self.supplier, group_code='IFAR', group_name='Other IFAR')
        membership = WebsiteVehicleGroup.objects.create(category=self.category, vehicle_group=other)
        migration = import_module('suppliers.migrations.0072_website_group_fleet_details')
        migration.configure_website_fleet(apps, connection.schema_editor())
        records = {row.vehicle_group.group_code: (row.category.code, row.is_hybrid, row.transmission, row.featured_model)
                   for row in WebsiteVehicleGroup.objects.filter(vehicle_group__supplier=kaizen)
                   .exclude(pk=large_membership.pk).select_related('category','vehicle_group')}
        self.assertEqual(records, {
            'CLAH': ('family-car', True, 'AUTOMATIC', 'Toyota Corolla'),
            'CFAH': ('small-suv', True, 'AUTOMATIC', 'Toyota Yaris Cross'),
            'IFMR': ('midsize-suv', False, 'MANUAL', 'Nissan Qashqai'),
            'IFAR': ('midsize-suv', False, 'AUTOMATIC', 'Nissan Qashqai'),
            'IFAH': ('midsize-suv', True, 'AUTOMATIC', 'Toyota C-HR'),
            'PFAH': ('premium-suv', True, 'AUTOMATIC', 'Lexus NX'),
        })
        membership.refresh_from_db()
        self.assertIsNone(membership.is_hybrid)
        large_membership.refresh_from_db()
        self.assertFalse(large_membership.is_hybrid)

    def selection(self, action='offer', driver_count=1):
        response = self.client.post(f'{self.url}?lang=en', {**self.data, 'luggage': 2, 'driver_count': driver_count})
        return {'selection': response.context['selection_token'], 'action': action,
                'selected_options': [str(self.group.pk)], 'customer_name': 'Test Renter',
                'customer_email': 'renter@example.com'}

    def configure_booking(self):
        cfg = CustomerBookingSettings.objects.first()
        cfg.enabled, cfg.owner_email, cfg.public_base_url = True, 'owner@example.com', 'https://testserver'
        cfg.wording = json.loads(Path(__file__).with_name('customer_booking_copy.json').read_text(encoding='utf-8'))
        cfg.save(update_fields=['enabled', 'owner_email', 'public_base_url', 'wording'])

    def configure_driver_terms(self, *, minimum_age=18):
        self.supplier.minimum_driver_age = minimum_age
        self.supplier.minimum_license_months = 6
        self.supplier.included_driver_count = 2
        self.supplier.booking_email = 'supplier@example.com'
        self.supplier.customer_conditions = {'driver_rules': {
            'surcharge_age_below': 24, 'surcharge_license_months_below': 12,
        }}
        self.supplier.save()

    def test_selection_emails_one_offer_with_booking_link_and_the_saved_price(self):
        self.configure_booking()
        before = Quote.objects.count()
        form = self.selection()
        first = self.client.post(f'{self.url}?lang=en', form)
        second = self.client.post(f'{self.url}?lang=en', form)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(Quote.objects.count(), before + 1)
        quote = WebsiteQuoteSubmission.objects.get().quote
        option, = quote.options.all()
        self.assertEqual(option.total_price_gross, Decimal(1075))
        self.assertEqual(option.calculation_snapshot['website_presentation']['photo']['name'], 'Nissan Qashqai')
        self.assertIn('Number of suitcases', quote.customer_notes)
        self.assertContains(self.client.get(first.url), 'Your quote is on its way')
        preview = self.client.get(reverse('quotes:quote_preview', args=[quote.quote_number]))
        self.assertContains(preview, 'fleet-qashqai')
        self.assertContains(preview, 'Illustration only')
        message, = mail.outbox
        self.assertEqual(message.to, ['renter@example.com'])
        self.assertIn('/customer-booking/', message.alternatives[0].content)
        self.assertIn('1075.00 PLN', message.body)

    def test_missing_selection_explains_the_requested_action_in_both_languages(self):
        for language in ('he', 'en'):
            url = f'{self.url}?lang={language}'
            result = self.client.post(url, self.data)
            self.assertContains(result, 'class="selection-tip"')
            self.assertNotContains(result, 'class="errorlist"')
            for action, key in [('choose', 'one_for_booking'), ('offer', 'choose_for_email')]:
                with self.subTest(language=language, action=action):
                    response = self.client.post(url, {
                        'selection': result.context['selection_token'], 'action': action,
                        'customer_name': 'Test Renter', 'customer_email': 'test@example.com',
                    })
                    self.assertContains(response, response.context['copy'][key])
                    self.assertContains(response, 'id="id_selected_options_error"')
                    self.assertContains(response, 'aria-describedby="id_selected_options_error"')
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        self.assertFalse(mail.outbox)

    def test_invalid_offer_email_identifies_the_field_without_sending(self):
        response = self.client.post(self.url, {**self.selection(), 'customer_email': 'invalid@'})
        self.assertFormError(response.context['selection'], 'customer_email', response.context['copy']['invalid_email'])
        self.assertContains(response, 'id="id_customer_email_error"')
        self.assertFalse(mail.outbox)

    def test_category_error_is_linked_to_choices_and_distinct_from_guidance(self):
        response = self.client.post(self.url, {**self.data, 'categories': []})
        self.assertContains(response, response.context['copy']['choose_categories'])
        self.assertContains(response, 'id="id_categories_error"')
        self.assertContains(response, 'aria-describedby="id_categories_error"')
        self.assertContains(response, 'class="notice" role="alert"')

    def test_comparison_explains_both_actions_before_the_options(self):
        for language in ('he', 'en'):
            with self.subTest(language=language):
                response = self.client.post(f'{self.url}?lang={language}', self.data)
                copy = response.context['copy']
                self.assertContains(response, copy['offers_next_email'])
                self.assertContains(response, copy['offers_next_booking'])
                self.assertLess(response.content.index(b'class="offers-next"'),
                                response.content.index(b'class="result-grid"'))

    def test_advance_payment_follows_pickup_and_is_kept_with_the_emailed_offer(self):
        self.configure_booking()
        foreign = OfferCity.objects.create(name='Test Pickup', label='Test Pickup',
                                          country='Czechia', cross_border_required=True)
        CityServiceRule.objects.create(city=foreign, supplier=self.supplier)
        form_page = self.client.get(f'{self.url}?lang=en')
        self.assertIn(foreign.name, form_page.context['form'].prepaid_pickup_cities)
        self.assertNotIn('Kraków', form_page.context['form'].prepaid_pickup_cities)
        for route in ({}, {'return_city': foreign.name}):
            domestic = self.client.post(f'{self.url}?lang=en', {**self.data, **route})
            self.assertTrue(domestic.context['results'])
            self.assertNotContains(domestic, domestic.context['copy']['prepayment_text'])
        foreign_pickup = self.client.post(f'{self.url}?lang=en', {**self.data, 'pickup_city': foreign.name})
        notice = foreign_pickup.context['copy']['prepayment_text']
        self.assertContains(foreign_pickup, notice)
        choice = {'selection': foreign_pickup.context['selection_token'], 'selected_options': [str(self.group.pk)]}
        booking = self.client.post(f'{self.url}?lang=en', {**choice, 'action': 'choose'})
        self.assertContains(booking, notice)
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        email = self.client.post(f'{self.url}?lang=en', {
            **choice, 'action': 'offer', 'customer_name': 'Test Renter', 'customer_email': 'renter@example.com',
        })
        self.assertEqual(email.status_code, 302)
        saved = WebsiteQuoteSubmission.objects.get().quote.options.get()
        self.assertEqual(saved.calculation_snapshot['prepayment_notice'], {'English': notice})
        message, = mail.outbox
        self.assertIn(notice, message.body)
        self.assertIn(escape(notice), message.alternatives[0].content)
        link = CustomerBookingLink.objects.get(quote=saved.quote, revoked=False)
        booking_url = reverse('quotes:customer_booking', args=[secret(link), saved.pk])
        self.assertContains(self.client.get(booking_url), notice)

    def test_uncertain_email_delivery_is_not_sent_a_second_time(self):
        self.configure_booking()
        form = self.selection()
        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=SMTPException('test timeout')) as send:
            for attempt in range(2):
                response = self.client.post(f'{self.url}?lang=en', form)
                self.assertContains(response, response.context['copy']['offer_email_pending'])
            self.assertEqual(send.call_count, 1)
        submission = WebsiteQuoteSubmission.objects.get()
        self.assertEqual(submission.email_state, 'SENDING')
        self.assertFalse(submission.quote.email_deliveries.exists())

    def test_new_price_is_shown_before_any_quote_is_created(self):
        form = self.selection()
        VehicleRate.objects.filter(vehicle_group=self.group).update(daily_rate_gross=120)
        response = self.client.post(f'{self.url}?lang=en', form)
        self.assertContains(response, 'price or deposit has changed')
        self.assertContains(response, '1275.00 PLN')
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())

    def test_selection_signature_is_bound_to_the_employee(self):
        form = self.selection()
        self.client.force_login(get_user_model().objects.create_user(username='other-pilot-staff', is_staff=True))
        response = self.client.post(f'{self.url}?lang=en', form)
        self.assertContains(response, 'calculation has expired')
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())

    def test_checkout_shows_the_service_for_each_stop_in_both_languages(self):
        self.configure_booking()
        for language in ('he', 'en'):
            url = f'{self.url}?lang={language}'
            for pickup, dropoff in [('AIRPORT', 'CITY_BRANCH'), ('ADDRESS', 'AIRPORT'), ('CITY_BRANCH', 'ADDRESS')]:
                with self.subTest(language=language, pickup=pickup, dropoff=dropoff):
                    result = self.client.post(url, {**self.data, 'pickup_service': pickup, 'return_service': dropoff})
                    copy = result.context['copy']
                    page = self.client.post(url, {'action': 'choose', 'selection': result.context['selection_token'],
                                                  'selected_options': [str(self.group.pk)]})
                    self.assertContains(page, 'class="booking-stop"', count=2)
                    _, first, second = page.content.decode().split('class="booking-stop"')
                    self.assertIn(f'class="stop-service">{copy["services"][pickup]}</span>', first)
                    expected = copy['return_address_service'] if dropoff == 'ADDRESS' else copy['services'][dropoff]
                    self.assertIn(f'class="stop-service">{expected}</span>', second)
                    self.assertIn('19.04.2027 08:00', first)
                    self.assertIn('28.04.2027 19:00', second)

    def test_continue_opens_all_booking_details_without_creating_a_request(self):
        self.configure_booking()
        before = (Booking.all_objects.count(), Quote.objects.count())
        form = self.selection()
        choose = {key: form[key] for key in ('selection', 'selected_options')}
        response = self.client.post(f'{self.url}?lang=en', {**choose, 'action': 'choose'})
        self.assertContains(response, 'Booking details')
        self.assertContains(response, response.context['copy']['edit_drivers'])
        self.assertContains(response, '<fieldset disabled data-edit-fields>')
        self.assertContains(response, 'value="reprice_drivers"')
        self.assertNotContains(response, 'data-driver-exception')
        self.assertContains(response, '<strong class="booking-language">in English</strong>')
        self.assertContains(response, 'I don’t have a flight number')
        self.assertContains(response, 'Send the request to Idan for review')
        self.assertContains(response, 'Send the request to the rental company')
        self.assertNotIn('driver_2_name', response.context['booking_form'].fields)
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        response = self.client.post(f'{self.url}?lang=en', {**choose, 'action': 'results'})
        self.assertContains(response, '19.04.2027 08:00')
        self.assertContains(response, 'Back to trip details and vehicle groups')
        self.assertContains(response, response.context['copy']['offers_next_email'])
        self.assertNotContains(response, 'Price breakdown')
        edited = self.client.post(self.url, {'selection': response.context['selection_token'], 'action': 'edit'})
        self.assertContains(edited, 'value="19.04.2027"')
        self.assertIn('midsize-suv', edited.context['form']['categories'].value())
        self.assertEqual((Booking.all_objects.count(), Quote.objects.count()), before)
        self.assertFalse(mail.outbox)

    def booking_details(self, *, action='send_booking', driver_count=2):
        form = self.selection(driver_count=driver_count)
        return {
            'selection': form['selection'], 'selected_options': form['selected_options'], 'action': action,
            'email': 'renter@example.com', 'phone': '972-52-0000000+', 'address': '', 'consent': 'on',
            'driver_count': driver_count, 'driver_1_name': 'Test Renter', 'driver_2_name': 'Second Driver',
        }

    def test_submit_with_second_driver_and_no_flight_uses_existing_supplier_delivery_once(self):
        self.configure_booking()
        self.configure_driver_terms()
        form = {**self.booking_details(), 'no_flight': 'on'}
        first = self.client.post(f'{self.url}?lang=en', form)
        self.assertEqual(first.status_code, 302, getattr(first.context, 'notice', ''))
        self.assertTrue(urlsplit(first.url).path.startswith('/customer-booking/'))
        booking = Booking.objects.get()
        self.assertEqual(booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(booking.flight_number, '')
        self.assertEqual(list(booking.drivers.order_by('display_order').values_list('first_name', 'last_name')),
                         [('Test', 'Renter'), ('Second', 'Driver')])
        self.assertEqual(booking.total_price_gross, Decimal(1075))
        repeat = self.client.post(f'{self.url}?lang=en', form)
        self.assertEqual(repeat.url, first.url)
        self.assertEqual(SupplierEmailDelivery.objects.filter(booking=booking, status='SENT').count(), 1)
        self.assertEqual(len([message for message in mail.outbox if message.to == ['supplier@example.com']]), 1)
        status = self.client.get(first.url)
        self.assertContains(status, 'Back to your offers')
        returned = self.client.get(f'{self.url}?resume={booking.source_quote_id}')
        self.assertTrue(returned.context['results'][0]['checked'])

    def test_direct_send_and_review_require_complete_booking_details(self):
        self.configure_booking()
        self.configure_driver_terms()
        form = self.booking_details(driver_count=1)
        missing = self.client.post(f'{self.url}?lang=en', form)
        self.assertIn('flight', missing.context['booking_form'].errors)
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        review = {**form, 'action': 'review', 'no_flight': 'on'}
        for field, value in [('no_flight',''), ('phone',''), ('consent',''), ('email',''),
                             ('driver_1_name','שם משפחה'), ('driver_1_name','Test')]:
            rejected = self.client.post(f'{self.url}?lang=en', {**review, field:value})
            error = 'flight' if field == 'no_flight' else field
            self.assertIn(error, rejected.context['booking_form'].errors)
            self.assertFalse(WebsiteQuoteSubmission.objects.exists())
            self.assertFalse(CustomerBookingLink.objects.exists())
            self.assertFalse(mail.outbox)
        done = self.client.post(f'{self.url}?lang=en', review)
        self.assertEqual(done.status_code, 302)
        link = CustomerBookingLink.objects.get()
        self.assertEqual(link.state, CustomerBookingLink.OWNER_REVIEW)
        self.assertEqual(link.draft_data['no_flight'], 'on')
        self.assertFalse(Booking.all_objects.exists())
        self.assertFalse(mail.outbox)

    def test_pickup_without_an_online_tariff_has_an_explanation(self):
        response = self.client.post(f'{self.url}?lang=en', {**self.data, 'categories': ['special-pickup']})
        self.assertContains(response, 'needs a price and availability check')
        self.assertEqual(response.context['results'], [])

    def test_driver_yes_opens_details_and_no_ignores_stale_input_in_both_languages(self):
        for language, yes, no in [('he', 'כן', 'לא'), ('en', 'Yes', 'No')]:
            url = f'{self.url}?lang={language}'
            response = self.client.get(url)
            self.assertContains(response, f'<option value="review">{yes}</option>')
            self.assertContains(response, f'<option value="standard">{no}</option>')
            response = self.client.post(url, {**self.data, 'driver_profile': 'standard',
                'driver_1_age': 20, 'driver_1_license_months': 5, 'driver_1_young': 'on'})
            self.assertFalse(response.context['form'].show_driver_details)
            self.assertEqual(response.context['form'].cleaned_data['driver_requirements'], {})
            self.assertTrue(response.context['results'])

    def test_multiple_drivers_only_require_complete_rows_for_affected_drivers(self):
        reviewed = {**self.data, 'driver_count': 2, 'driver_profile': 'review'}
        response = self.client.post(self.url, reviewed)
        self.assertIn('driver_profile', response.context['form'].errors)
        self.assertFalse(response.context['results'])
        response = self.client.post(self.url, {**reviewed, 'driver_2_license_months': 0})
        form = response.context['form']
        self.assertIn('driver_2_age', form.errors)
        self.assertNotIn('driver_1_age', form.errors)
        self.assertFalse(response.context['results'])
        response = self.client.post(self.url, {**reviewed, 'driver_1_age': 23, 'driver_1_license_months': 12,
            'driver_2_age': 24, 'driver_2_license_months': 11})
        self.assertEqual(response.context['form'].cleaned_data['driver_requirements']['drivers'],
                         [{'age': 23, 'license_months': 12}, {'age': 24, 'license_months': 11}])
        response = self.client.post(self.url, {**reviewed, 'driver_2_age': 24, 'driver_2_license_months': 12})
        self.assertIn('driver_2_age', response.context['form'].errors)

    def test_driver_exception_requires_both_details_before_calculation(self):
        response = self.client.post(f'{self.url}?lang=en', {**self.data, 'driver_profile': 'review'})
        self.assertContains(response, response.context['copy']['driver_months'])
        self.assertIn('driver_1_age', response.context['form'].errors)
        self.assertIn('driver_1_license_months', response.context['form'].errors)
        self.assertEqual(response.context['results'], [])

    def test_young_second_driver_is_priced_and_prefilled_on_booking_form(self):
        self.configure_booking()
        self.configure_driver_terms()
        fee = self.add_extra('YOUNG_DRIVER', 30)
        fee.rates.update(calculation_type='PER_DRIVER_DAY')
        reviewed = {**self.data, 'driver_count': 2, 'driver_profile': 'review',
                    'driver_2_age': 20, 'driver_2_license_months': 8}
        response = self.client.post(f'{self.url}?lang=en', reviewed)
        result, = response.context['results']
        self.assertEqual(result['total'], Decimal(1375))
        self.assertEqual(response.context['trip'].driver_requirements, {
            'exception': True, 'drivers': [{'age': 20, 'license_months': 8}],
        })
        checkout = self.client.post(f'{self.url}?lang=en', {'action': 'choose',
            'selection': response.context['selection_token'], 'selected_options': [str(self.group.pk)]})
        form = checkout.context['booking_form']
        self.assertFalse(form['driver_1_young'].value())
        self.assertTrue(form['driver_2_young'].value())
        self.assertEqual(form['driver_2_age'].value(), 20)
        self.assertEqual(form['driver_2_license_months'].value(), 8)
        editor, booking = checkout.content.decode().split('</dialog>')
        self.assertIn('<fieldset disabled data-edit-fields>', editor)
        for field in ('driver_2_age', 'driver_2_license_months'):
            self.assertIn(f'name="{field}"', editor)
            self.assertNotIn(f'name="{field}"', booking)
        self.assertContains(checkout, 'class="priced-profile"', count=1)
        selection = {'selection': response.context['selection_token'], 'selected_options': [str(self.group.pk)]}
        edited = self.client.post(self.url, {**selection, 'action': 'edit'})
        self.assertEqual(edited.context['form']['driver_2_age'].value(), 20)
        self.assertEqual(edited.context['results'], [])
        submitted = {**selection, 'action': 'review', 'email': 'test@example.com', 'driver_1_name': 'Test Renter',
                     'driver_2_name': 'Test Driver', 'phone':'123456789', 'no_flight':'on', 'consent':'on'}
        missing_name = self.client.post(self.url, {**submitted, 'driver_2_name':''})
        self.assertIn('driver_2_name', missing_name.context['booking_form'].errors)
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        for change in ({'driver_count': 1}, {'driver_2_age': 26}, {'driver_2_license_months': 24}):
            rejected = self.client.post(self.url, {**submitted, **change})
            self.assertContains(rejected, rejected.context['copy']['driver_reprice'])
            self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        self.assertEqual(self.client.post(self.url, submitted).status_code, 302)
        draft = CustomerBookingLink.objects.get().draft_data
        self.assertEqual(draft['driver_count'], '2')
        self.assertFalse(draft['driver_1_young'])
        self.assertEqual(draft['driver_2_young'], 'on')
        self.assertEqual(draft['driver_2_age'], '20')
        self.assertEqual(draft['driver_2_license_months'], '8')

        self.supplier.minimum_driver_age = 21
        self.supplier.save(update_fields=['minimum_driver_age'])
        response = self.client.post(f'{self.url}?lang=en', reviewed)
        self.assertEqual(response.context['results'], [])
        self.assertContains(response, 'Minimum age 21. Licence held for at least 6 months.')

    def test_earlier_return_cannot_show_a_price(self):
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

    def test_booking_uses_the_young_driver_price_without_asking_again(self):
        self.configure_booking()
        self.configure_driver_terms()
        self.add_extra('YOUNG_DRIVER', 30).rates.update(calculation_type='PER_DRIVER_DAY')
        response = self.client.post(self.url, {**self.data, 'driver_profile': 'review',
            'driver_1_age': 22, 'driver_1_license_months': 8})
        submitted = self.client.post(self.url, {
            'action': 'send_booking', 'selection': response.context['selection_token'],
            'selected_options': [str(self.group.pk)], 'driver_1_name': 'Test Renter',
            'email': 'test@example.com', 'phone': '972520000000', 'no_flight': 'on', 'consent': 'on',
        })
        self.assertEqual(submitted.status_code, 302)
        self.assertEqual(Booking.objects.get().total_price_gross, Decimal(1375))

    def test_no_standard_offer_when_licence_requirement_is_unknown(self):
        self.supplier.minimum_license_months = None
        self.supplier.save(update_fields=['minimum_license_months'])
        response = self.client.post(self.url, self.data)
        self.assertEqual(response.context['results'], [])
        self.assertContains(response, response.context['copy']['driver_conditions_missing'])

    def test_child_seat_guide_next_to_seats_in_pilot_and_private_offer(self):
        self.configure_booking()
        self.add_extra('CHILD_SEAT', 15)
        self.supplier.supplier_name = 'CarFree'
        self.supplier.save(update_fields=['supplier_name'])
        pdf = b'%PDF-1.4\n'
        with TemporaryDirectory() as temp_dir, self.settings(MEDIA_ROOT=temp_dir):
            folder = Path(temp_dir, 'customer-guides')
            folder.mkdir()
            missing = self.client.post(self.url, {**self.data, 'child_seat_quantity': 2})
            page = self.client.post(self.url, {'action': 'choose',
                'selection': missing.context['selection_token'], 'selected_options': [str(self.group.pk)]})
            self.assertContains(page, page.context['copy']['seat_guide_missing'])
            self.assertNotContains(page, 'class="guide-link"')
            (folder / 'Car_Free_Child_Seat.pdf').write_bytes(pdf)
            guide_url = reverse('quotes:website_quote_pilot_seat_guide', args=[self.supplier.supplier_code])
            self.assertNotContains(self.client.post(self.url, self.data), guide_url)
            response = self.client.post(self.url, {**self.data, 'child_seat_quantity': 1})
            self.assertContains(response, guide_url)
            self.assertContains(response, '1090.00 PLN')
            checkout = self.client.post(self.url, {'action': 'choose',
                'selection': response.context['selection_token'], 'selected_options': [str(self.group.pk)]})
            self.assertContains(checkout, guide_url, count=1)
            page = checkout.content.decode()
            self.assertLess(page.index('class="child-seats"'), page.index(guide_url))
            self.assertLess(page.index(guide_url), page.index('data-customer-seat='))
            self.assertContains(checkout, 'target="_blank" rel="noopener noreferrer"')
            guide = self.client.get(guide_url)
            self.assertEqual(guide.headers['Content-Type'], 'application/pdf')
            self.assertEqual(b''.join(guide.streaming_content), pdf)
            guide.close()
            sent = self.client.post(self.url, {'action': 'offer', 'customer_name': 'Test Renter',
                'customer_email': 'test@example.com', 'selection': response.context['selection_token'],
                'selected_options': [str(self.group.pk)]})
            self.assertEqual(sent.status_code, 302)
            link = CustomerBookingLink.objects.get()
            url = reverse('quotes:customer_booking', args=[secret(link), link.quote.options.get().pk])
            self.client.logout()
            self.assertEqual(self.client.get(guide_url).status_code, 302)
            offer = self.client.get(url)
            self.assertContains(offer, 'href="?guide=child-seat"', count=1)
            self.assertNotContains(offer, guide_url)
            self.assertNotContains(offer, 'data-driver-exception')
            self.assertNotContains(offer, 'name="driver_count"')
            download = self.client.get(url + '?guide=child-seat')
            self.assertEqual(download.headers['Content-Type'], 'application/pdf')
            self.assertEqual(b''.join(download.streaming_content), pdf)
            download.close()
            link.revoked = True
            link.save(update_fields=['revoked'])
            self.assertEqual(self.client.get(url + '?guide=child-seat').status_code, 404)
