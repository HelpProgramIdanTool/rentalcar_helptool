from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.template.loader import render_to_string
from suppliers import test_recurring_prices as starting_data
from suppliers.models import SupplierExtra, SupplierExtraRate
from customers.models import Customer
from .models import Quote, QuoteOption
from .services import calculate_quote_options
from .views import _quote_preview_context


class PricePreviewTests(TestCase):
    def test_preview_calculates_only_matching_transmissions_and_imported_categories(self):
        from unittest.mock import patch
        from suppliers.models import VehicleGroup, WebsiteVehicleCategory, WebsiteVehicleGroup
        self.group.transmission = 'AUTOMATIC'
        self.group.save(update_fields=['transmission'])
        manual, unknown = [
            VehicleGroup.objects.create(supplier=self.supplier, group_code=code, group_name=code,
                                        rate_source_group=self.group)
            for code in ('TEST-M', 'TEST-U')
        ]
        WebsiteVehicleGroup.objects.create(vehicle_group=manual, transmission='MANUAL',
            category=WebsiteVehicleCategory.objects.get(code='midsize-suv'))
        all_ids = {self.group.pk, manual.pk, unknown.pk}
        cases = [
            ({}, all_ids),
            ({'transmission_filter': 'AUTOMATIC'}, {self.group.pk}),
            ({'transmission_filter': 'MANUAL'}, {manual.pk}),
            ({'transmission_filter': 'ANY'}, all_ids),
            ({'transmission_filter': 'ANY', 'preview_groups': str(manual.pk)}, {manual.pk}),
            ({'transmission_filter': 'AUTOMATIC', 'preview_groups': str(manual.pk)}, set()),
            ({'preview_groups': ''}, set()),
        ]
        for filters, expected in cases:
            with self.subTest(filters=filters), patch('quotes.price_preview.calculate_quote_options', return_value=[]) as calculate:
                response = self.client.post(self.url, {**self.data, **filters})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(set(map(int, response.json()['prices'])), expected)
                self.assertCountEqual([c.kwargs['vehicle_group'].pk for c in calculate.call_args_list], expected)

    def test_picker_defaults_to_automatic_and_keeps_existing_manual_and_mixed_quotes(self):
        from .forms import FirstInquiryForm
        from suppliers.models import VehicleGroup
        self.group.transmission = 'AUTOMATIC'
        self.group.save(update_fields=['transmission'])
        manual = VehicleGroup.objects.create(supplier=self.supplier, group_code='TEST-M', group_name='TEST-M',
                                             rate_source_group=self.group, transmission='MANUAL')
        for ids, expected in [([], 'AUTOMATIC'), ([manual.pk], 'MANUAL'), ([self.group.pk, manual.pk], 'ANY')]:
            with self.subTest(ids=ids):
                form = FirstInquiryForm(initial={'vehicle_groups': ids})
                self.assertEqual(form['transmission_filter'].value(), expected)
        html = self.client.get(reverse('quotes:new_inquiry')).content.decode()
        self.assertLess(html.index('name="cross_border_requested"'), html.index('name="transmission_filter"'))
        self.assertLess(html.index('name="transmission_filter"'), html.index('name="suppliers"'))
        self.assertIn('data-transmission="MANUAL"', html)
        self.assertEqual(html.count('name="transmission_filter"'), 3)

    def test_corrected_vehicle_names_reach_saved_offer_and_email_without_repricing(self):
        self.group.customer_name_he = 'TEST-HE-NINE-SEATS'
        self.group.customer_name_en = 'TEST-EN-NINE-SEATS'
        self.group.save(update_fields=['customer_name_he','customer_name_en'])
        option = QuoteOption.objects.create(quote=self.quote,supplier=self.supplier,vehicle_group=self.group,
            comparison_class=self.comparison,total_price_gross=428,supplier_name_snapshot='TEST-SUPPLIER',
            vehicle_group_name_snapshot='OLD INTERNAL CODE',calculation_snapshot={'hebrew_vehicle_class':'OLD TITLE',
                'base':'428','extras_total':'0','lines':[]})
        for language, marker in [('Hebrew','TEST-HE-NINE-SEATS'),('English','TEST-EN-NINE-SEATS')]:
            self.quote.language=language
            context=_quote_preview_context(self.quote,is_email=True)
            for template in ('quotes/quote_preview.html','quotes/quote_email.txt'):
                self.assertIn(marker,render_to_string(template,context))
        option.refresh_from_db()
        self.assertEqual(option.total_price_gross,428)
        self.assertEqual(option.calculation_snapshot['base'],'428')
        self.assertEqual(option.calculation_snapshot['extras_total'],'0')
        self.assertEqual(option.calculation_snapshot['lines'],[])

    def test_group_availability_depends_on_pickup_date_in_preview_and_calculation(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        self.group.available_from = date(2027, 4, 1)
        self.group.save(update_fields=['available_from'])
        for day, allowed in [('31-03-2027', False), ('01-04-2027', True), ('02-04-2027', True)]:
            with self.subTest(day=day):
                response = self.client.post(self.url, {**self.data, 'pickup_date':day, 'return_date':'03-04-2027'})
                self.assertEqual(response.status_code, 200)
                price = response.json()['prices'][str(self.group.pk)]
                self.assertEqual(price['available'], allowed)
                self.assertEqual(price.get('not_offered', False), not allowed)
                self.quote.pickup_datetime = datetime.strptime(day, '%d-%m-%Y').replace(hour=12, tzinfo=ZoneInfo('Europe/Warsaw'))
                self.quote.return_datetime = datetime(2027, 4, 3, 12, tzinfo=ZoneInfo('Europe/Warsaw'))
                self.quote.rental_days = (self.quote.return_datetime-self.quote.pickup_datetime).days
                self.assertEqual(bool(calculate_quote_options(self.quote)), allowed)

    def test_car_free_chain_update_does_not_disable_other_suppliers_chains(self):
        from importlib import import_module
        from django.apps import apps
        from suppliers.models import Supplier
        car_free, _ = Supplier.objects.get_or_create(supplier_code='01', defaults={'supplier_name': 'TEST-CAR-FREE'})
        chains, _ = SupplierExtra.objects.get_or_create(supplier=car_free, extra_code='SNOW_CHAINS',
            defaults={'name': 'TEST-CHAINS'})
        SupplierExtra.objects.filter(pk=chains.pk).update(is_active=True)
        other = SupplierExtra.objects.create(supplier=self.supplier, extra_code='SNOW_CHAINS', name='TEST-OTHER-CHAINS')
        configure = import_module('suppliers.migrations.0043_disable_car_free_snow_chains').disable_unavailable_chains
        configure(apps, None)
        configure(apps, None)
        chains.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(chains.is_active)
        self.assertTrue(other.is_active)

    def test_disabled_snow_chains_are_not_advertised_as_optional(self):
        chains = SupplierExtra.objects.create(supplier=self.supplier,
            extra_code='SNOW_CHAINS', name='TEST-CHAINS')
        SupplierExtraRate.objects.create(extra=chains, amount_gross=10,
            calculation_type='PER_DAY', valid_from=date(2026, 1, 1))
        available, = calculate_quote_options(self.quote)
        self.assertTrue(any('שרשראות' in line for line in available['excluded_items']))
        chains.is_active = False
        chains.save(update_fields=['is_active'])
        unavailable, = calculate_quote_options(self.quote)
        self.assertFalse(any('שרשראות' in line for line in unavailable['excluded_items']))
        self.assertEqual(available['total'], unavailable['total'])

    def test_disabled_navigation_is_not_advertised_as_paid_optional_service(self):
        navigation = SupplierExtra.objects.create(supplier=self.supplier,
            extra_code='NAVIGATION', name='TEST-NAVIGATION')
        SupplierExtraRate.objects.create(extra=navigation, amount_gross=10,
            calculation_type='PER_DAY', valid_from=date(2026, 1, 1))
        available, = calculate_quote_options(self.quote)
        self.assertTrue(any('GPS' in line for line in available['excluded_items']))
        navigation.is_active = False
        navigation.save(update_fields=['is_active'])
        unavailable, = calculate_quote_options(self.quote)
        self.assertFalse(any('GPS' in line for line in unavailable['excluded_items']))
        self.assertEqual(available['total'], unavailable['total'])

    def test_one_rent_gps_data_update_leaves_other_suppliers_unchanged(self):
        from importlib import import_module
        from django.apps import apps
        from suppliers.models import Supplier
        one, _ = Supplier.objects.get_or_create(supplier_code='02', defaults={'supplier_name': 'TEST-ONE'})
        one_extra, _ = SupplierExtra.objects.get_or_create(supplier=one, extra_code='GPS',
            defaults={'name': 'TEST-GPS'})
        SupplierExtra.objects.filter(pk=one_extra.pk).update(is_active=True)
        other = SupplierExtra.objects.create(supplier=self.supplier, extra_code='GPS', name='TEST-OTHER-GPS')
        configure = import_module('suppliers.migrations.0042_disable_one_rent_gps').disable_unavailable_gps
        configure(apps, None)
        configure(apps, None)
        one_extra.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(one_extra.is_active)
        self.assertTrue(other.is_active)

    def test_seasonal_benefit_is_rendered_in_html_and_plaintext_and_removed_in_summer(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from .models import QuoteTemplate
        template = QuoteTemplate.objects.filter(language='Hebrew', is_active=True).first()
        template.presentation = {**template.presentation, 'seasonal_included_items': [{
            'start_month': 11, 'start_day': 1, 'end_month': 4, 'end_day': 30,
            'text': 'TEST-SEASONAL-WORDING'}]}
        template.save(update_fields=['presentation'])
        self.supplier.included_benefits = ['TEST-SUPPLIER-ONLY']
        self.supplier.save(update_fields=['included_benefits'])
        self.quote.pickup_datetime = datetime(2027, 11, 1, 12, tzinfo=ZoneInfo('Europe/Warsaw'))
        self.quote.return_datetime = datetime(2027, 11, 3, 12, tzinfo=ZoneInfo('Europe/Warsaw'))
        self.quote.save()
        option, = calculate_quote_options(self.quote)
        self.assertEqual(option['included_items'].count('TEST-SEASONAL-WORDING'), 1)
        saved = QuoteOption.objects.create(quote=self.quote, supplier=self.supplier,
            vehicle_group=self.group, comparison_class=self.comparison,
            total_price_gross=428, supplier_name_snapshot='TEST-SUPPLIER',
            calculation_snapshot={'included_items': []})
        context = _quote_preview_context(self.quote, is_email=True)
        for name in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
            self.assertIn('TEST-SEASONAL-WORDING', render_to_string(name, context))
        saved.refresh_from_db()
        self.assertEqual(saved.total_price_gross, Decimal('428'))
        self.quote.pickup_datetime = datetime(2027, 7, 1, 12, tzinfo=ZoneInfo('Europe/Warsaw'))
        self.quote.return_datetime = datetime(2027, 7, 3, 12, tzinfo=ZoneInfo('Europe/Warsaw'))
        self.quote.save()
        context = _quote_preview_context(self.quote, is_email=True)
        for name in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
            self.assertNotIn('TEST-SEASONAL-WORDING', render_to_string(name, context))

    def test_required_benefit_survives_supplier_custom_benefits_in_all_offer_formats(self):
        from .models import QuoteTemplate
        template = QuoteTemplate.objects.filter(language='Hebrew', is_active=True).first()
        template.presentation = {**template.presentation, 'required_included_items': ['TEST-REQUIRED-BENEFIT']}
        template.save(update_fields=['presentation'])
        self.supplier.included_benefits = ['TEST-SUPPLIER-BENEFIT']
        self.supplier.save(update_fields=['included_benefits'])
        option, = calculate_quote_options(self.quote)
        self.assertEqual(option['included_items'].count('TEST-REQUIRED-BENEFIT'), 1)
        self.assertIn('TEST-SUPPLIER-BENEFIT', option['included_items'])
        saved = QuoteOption.objects.create(quote=self.quote, supplier=self.supplier,
            vehicle_group=self.group, comparison_class=self.comparison,
            total_price_gross=428, supplier_name_snapshot='TEST-SUPPLIER',
            calculation_snapshot={'included_items': []})
        context = _quote_preview_context(self.quote, is_email=True)
        for name in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
            output = render_to_string(name, context)
            self.assertIn('TEST-REQUIRED-BENEFIT', output)
            self.assertIn('TEST-SUPPLIER-BENEFIT', output)
        saved.refresh_from_db()
        self.assertEqual(saved.total_price_gross, Decimal('428'))

    def setUp(self):
        starting_data.RecurringQuoteTests.setUp(self)
        self.client.force_login(get_user_model().objects.create_user(username='preview-test'))
        self.url=reverse('quotes:preview_prices')
        self.data={'suppliers':[self.supplier.pk], 'pickup_date':'30-05-2027','pickup_time':'12:00',
                   'return_date':'03-06-2027','return_time':'12:00','pickup_city':'Kraków','return_city':'Kraków',
                   'pickup_service':'AIRPORT','return_service':'AIRPORT','driver_count':2}

    def test_preview_matches_final_calculation_and_creates_no_records(self):
        before=(Quote.objects.count(),Customer.objects.count(),QuoteOption.objects.count())
        response=self.client.post(self.url,self.data)
        self.assertEqual(response.status_code,200,response.content)
        price=response.json()['prices'][str(self.group.pk)]
        final,=calculate_quote_options(self.quote)
        self.assertEqual(Decimal(price['total']),final['total'])
        self.assertEqual(price['currency'],final['currency'])
        self.assertEqual(before,(Quote.objects.count(),Customer.objects.count(),QuoteOption.objects.count()))

    def test_live_price_includes_night_service_and_requested_seat_quantity(self):
        for code,amount,kind in [('OUT_OF_HOURS',43,'PER_UNIT'),('CHILD_SEAT',5,'PER_DAY')]:
            extra=SupplierExtra.objects.create(supplier=self.supplier,extra_code=code,name='TEST-'+code)
            SupplierExtraRate.objects.create(extra=extra,amount_gross=amount,calculation_type=kind,valid_from=date(2026,1,1))
        response=self.client.post(self.url,{**self.data,'return_time':'07:00','extra_choices':['CHILD_SEAT'],'child_seat_quantity':2})
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(Decimal(response.json()['prices'][str(self.group.pk)]['total']),Decimal(400+28+43+40))

    def test_missing_requested_extra_does_not_show_partial_total(self):
        response=self.client.post(self.url,{**self.data,'extra_choices':['CHILD_SEAT'],'child_seat_quantity':1})
        price=response.json()['prices'][str(self.group.pk)]
        self.assertFalse(price['available'])
        self.assertNotIn('total',price)

    def test_invalid_dates_clear_prices(self):
        response=self.client.post(self.url,{**self.data,'return_date':'01-05-2027'})
        self.assertEqual(response.status_code,400)
        self.assertEqual(response.json()['prices'],{})

    def test_unselected_supplier_is_not_priced_and_login_is_required(self):
        response=self.client.post(self.url,{**self.data,'suppliers':[]})
        self.assertEqual(response.json()['prices'],{})
        self.client.logout()
        self.assertEqual(self.client.post(self.url,self.data).status_code,302)

    def test_badge_comes_from_supplier_data_in_html_and_plain_text(self):
        self.supplier.offer_badges={'Hebrew':['TEST-AGE-BADGE', 'TEST-INSURANCE-BADGE']}
        self.supplier.save()
        self.quote.language='Hebrew'
        self.quote.save()
        option=QuoteOption.objects.create(quote=self.quote,supplier=self.supplier,vehicle_group=self.group,
            comparison_class=self.comparison,total_price_gross=428,supplier_name_snapshot='TEST-SUPPLIER')
        context=_quote_preview_context(self.quote,is_email=True)
        for template in ('quotes/quote_preview.html','quotes/quote_email.txt'):
            rendered = render_to_string(template,context)
            self.assertIn('TEST-AGE-BADGE', rendered)
            self.assertIn('TEST-INSURANCE-BADGE', rendered)
        self.supplier.offer_badges={}
        self.supplier.save()
        context=_quote_preview_context(self.quote,is_email=True)
        self.assertNotIn('TEST-AGE-BADGE',render_to_string('quotes/quote_preview.html',context))

    def test_supplier_badge_is_visible_in_each_offer_language(self):
        self.supplier.offer_badges = {language: [f'TEST-BADGE-{language}']
            for language in ('Hebrew', 'English', 'Russian', 'Polish')}
        self.supplier.save(update_fields=['offer_badges'])
        QuoteOption.objects.create(quote=self.quote,supplier=self.supplier,vehicle_group=self.group,
            comparison_class=self.comparison,total_price_gross=428,supplier_name_snapshot='TEST-SUPPLIER')
        for language in self.supplier.offer_badges:
            self.quote.language = language
            context = _quote_preview_context(self.quote, is_email=True)
            for template in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
                self.assertIn(f'TEST-BADGE-{language}', render_to_string(template, context))

    def test_english_route_and_vehicle_details_use_translations_and_supplier_badges(self):
        self.quote.language = 'English'
        self.quote.return_address = 'כתובת המלון שלכם'
        self.quote.save()
        self.group.fuel_type_note = 'היברידי'
        self.group.luggage_volume_liters = 321
        self.group.save()
        self.supplier.offer_badges = {'English': ['TEST-GUARANTEE'], 'Hebrew': ['HEBREW-BADGE']}
        self.supplier.save()
        QuoteOption.objects.create(quote=self.quote, supplier=self.supplier, vehicle_group=self.group,
            comparison_class=self.comparison, total_price_gross=428, supplier_name_snapshot='TEST-SUPPLIER')
        context = _quote_preview_context(self.quote, is_email=True)
        self.assertIn('Your hotel address', context['return_location'])
        for template in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
            html = render_to_string(template, context)
            self.assertIn('TEST-GUARANTEE', html)
            self.assertIn('Hybrid', html)
            self.assertIn('321 litres', html)
            self.assertNotIn('כתובת המלון', html)
            self.assertNotIn('HEBREW-BADGE', html)
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.return_address, 'כתובת המלון שלכם')

    def test_polish_offer_has_polish_content_and_no_hebrew_fallback(self):
        import re
        from .localization import offer_subject
        from .models import QuoteTemplate
        self.quote.language = 'Polish'
        self.quote.return_address = 'כתובת המלון שלכם'
        self.quote.save()
        self.supplier.offer_badges = {'Hebrew': ['התחייבות לרכב עד גיל שנתיים']}
        self.supplier.save()
        self.group.fuel_type_note = 'היברידי'
        self.group.save()
        checklist = QuoteTemplate.objects.get(language='Polish', is_active=True).blocks.get(block_key='ORDER_DETAILS')
        checklist.title = 'TEST POLISH BOOKING CHECKLIST'
        checklist.save(update_fields=['title'])
        QuoteOption.objects.create(quote=self.quote, supplier=self.supplier, vehicle_group=self.group,
            comparison_class=self.comparison, total_price_gross=428, supplier_name_snapshot='TEST-SUPPLIER')
        context = _quote_preview_context(self.quote, is_email=True)
        for template in ('quotes/quote_preview.html', 'quotes/quote_email.txt'):
            output = render_to_string(template, context)
            self.assertIn(checklist.title, output)
            self.assertIn('Gwarancja: samochód nie starszy niż 2 lata', output)
            self.assertIn('Adres Państwa hotelu', output)
            self.assertIn('Hybryda', output)
            self.assertFalse(re.search('[\u0590-\u05ff]', output))
        self.assertEqual(offer_subject(self.quote), 'Oferta wynajmu samochodu w Polsce')

    def test_every_selectable_language_has_an_active_template(self):
        from .forms import FirstInquiryForm
        from .models import QuoteTemplate
        for language, _ in FirstInquiryForm.LANGUAGE_CHOICES:
            self.assertTrue(QuoteTemplate.objects.filter(language=language, is_active=True).exists(), language)

    def test_preview_has_send_actions_at_both_ends_but_email_has_none(self):
        context = _quote_preview_context(self.quote)
        html = render_to_string('quotes/quote_preview.html', context)
        self.assertEqual(html.count('class="action-primary"'), 2)
        self.assertEqual(html.count('id="copy-status"'), 1)
        self.assertLess(html.index('class="action-primary"'), html.index('class="card top"'))
        self.assertGreater(html.rindex('class="action-primary"'), html.index('class="card top"'))
        context['is_email'] = True
        email = render_to_string('quotes/quote_preview.html', context)
        self.assertNotIn('class="action-primary"', email)

    def test_extras_appear_before_vehicle_and_supplier_choices(self):
        html=self.client.get(reverse('quotes:new_inquiry')).content.decode()
        self.assertLess(html.index('name="extra_choices"'),html.index('name="suppliers"'))
        self.assertLess(html.index('name="cross_border_requested"'),html.index('name="vehicle_groups"'))
        self.assertIn('quotes/price_preview.js',html)
