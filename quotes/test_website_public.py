import re
from unittest.mock import patch

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from bookings.models import Booking
from . import test_website_quote_pilot as pilot
from .models import CustomerBookingLink, Quote, WebsiteQuoteSubmission


@override_settings(WORK_MAIL_MODE='live')
class PublicQuoteTests(TestCase):
    add_extra = pilot.WebsiteQuotePilotTests.add_extra
    selection = pilot.WebsiteQuotePilotTests.selection
    booking_details = pilot.WebsiteQuotePilotTests.booking_details

    def setUp(self):
        pilot.WebsiteQuotePilotTests.setUp(self)
        pilot.WebsiteQuotePilotTests.configure_booking(self)
        pilot.WebsiteQuotePilotTests.configure_driver_terms(self)
        self.client.logout()
        self.before = Quote.objects.count()
        self.url = reverse('quotes:website_quote')

    def challenge(self, data):
        response = self.client.post(self.url, data)
        self.assertContains(response, 'name="verification_code"')
        self.assertEqual(Quote.objects.count(), self.before)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 1)
        return re.search(r'\b[0-9]{6}\b', mail.outbox[0].body)[0]

    def test_optional_prices_cover_whole_trip_but_do_not_increase_total(self):
        seat = self.add_extra('CHILD_SEAT', 9)
        seat.rates.update(calculation_type='PER_DAY', maximum_amount_gross=70)
        for lang in ('he', 'en'):
            response = self.client.post(self.url+'?lang='+lang, {**self.data, 'cross_border_requested': ''})
            option, = response.context['results']
            self.assertEqual(option['total'], 1025)
            self.assertContains(response, '+70.00 PLN')
            self.assertContains(response, '+50.00 PLN')
            self.assertContains(response, response.context['copy']['rate_missing'])
            self.assertContains(response, response.context['copy']['multiple_title'])
            self.assertContains(response, response.context['copy']['booking_locked'])
            self.assertContains(response, 'aria-describedby="booking-help"')
        self.add_extra('SNOW_CHAINS', 0)
        updated = self.client.post(self.url, {**self.data, 'child_seat_quantity': 2})
        self.assertEqual(updated.context['results'][0]['total'], 1215)
        self.assertNotContains(updated, '+50.00 PLN')
        self.assertNotContains(updated, '+70.00 PLN')
        self.assertContains(updated, updated.context['copy']['no_fee'])

    def test_company_help_shows_only_confirmed_desks_for_this_side(self):
        from suppliers.models import SupplierLocation
        from .website_quote_pilot import pilot_copy
        self.supplier.supplier_name = 'Test Network'
        self.supplier.save(update_fields=['supplier_name'])
        location = SupplierLocation.objects.create(supplier=self.supplier, location_name='Test airport',
            location_code='DESK', city='Kraków', location_type='AIRPORT', airport_code='KRK',
            has_rental_desk=True, supports_return=False)
        for lang in ('he', 'en'):
            from copy import deepcopy
            copy = deepcopy(pilot_copy())
            copy[lang]['coverage']['testnetwork'] = 'TEST-NETWORK-' + lang
            with patch('quotes.website_quote_pilot.pilot_copy', return_value=copy):
                response = self.client.post(self.url+'?lang='+lang, self.data)
            self.assertContains(response, 'class="supplier-help"')
            help_text = response.content.decode().split('class="supplier-help"', 1)[1].split('</details>', 1)[0]
            self.assertIn('TEST-NETWORK-' + lang, help_text)
            self.assertNotIn('Krak', help_text)
            self.assertContains(response, response.context['copy']['airport_desk'], count=1)
            option, = response.context['results']
            self.assertEqual(option['pickup_desk'], 'KRK')
            self.assertEqual(option['return_desk'], '')
        location.has_rental_desk = False
        location.save()
        response = self.client.post(self.url, self.data)
        self.assertNotContains(response, response.context['copy']['airport_desk'])
        self.assertEqual(response.context['results'][0]['coverage'], '')

    def test_edit_drivers_inside_checkout_preserves_car_contact_and_reprices(self):
        extra = self.add_extra('YOUNG_DRIVER', 30)
        extra.rates.update(calculation_type='PER_DRIVER_DAY')
        data = {**self.booking_details(driver_count=1), 'action':'reprice_drivers', 'driver_count':2,
                'driver_profile':'review', 'driver_2_age':20, 'driver_2_license_months':8,
                'review_message':'Keep me', 'no_flight':'on', 'return_city':'Other'}
        result = self.client.post(self.url, data)
        self.assertTrue(result.context['repriced'])
        self.assertEqual(result.context['booking_choice']['group'], self.group)
        self.assertEqual(result.context['booking_choice']['total'], 1375)
        self.assertEqual(result.context['trip'].return_city, self.data['return_city'])
        self.assertNotEqual(data['selection'], result.context['selection_token'])
        form = result.context['booking_form']
        for field in ('driver_1_name','review_message','email','phone','no_flight'):
            self.assertEqual(form[field].value(), data[field])
        self.assertFalse(form['consent'].value())
        self.assertTrue(form['driver_2_young'].value())
        self.assertEqual(Quote.objects.count(), self.before)
        self.assertFalse(mail.outbox)
        review = self.client.post(self.url, {**data, 'action':'review', 'selection':result.context['selection_token']})
        self.assertEqual(review.status_code, 302)
        self.assertEqual(CustomerBookingLink.objects.get().quote.driver_count, 2)

    def test_invalid_driver_edit_keeps_original_offer_open(self):
        data = {**self.booking_details(driver_count=1), 'action':'reprice_drivers', 'driver_profile':'review'}
        for change in ({}, {'driver_1_age': 17, 'driver_1_license_months': 1}):
            result = self.client.post(self.url, {**data, **change})
            self.assertContains(result, 'data-reopen')
            self.assertEqual(result.context['selection_token'], data['selection'])
            self.assertEqual(result.context['booking_form']['email'].value(), data['email'])
            self.assertFalse(mail.outbox)

    def test_guest_form_is_separate_and_no_employee_example(self):
        self.assertEqual(self.client.get(reverse('quotes:website_quote_pilot')).status_code, 302)
        response = self.client.get(self.url+'?example=krakow')
        self.assertFalse(response.context['example'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response['Content-Language'], 'he')
        self.assertFalse(WebsiteQuoteSubmission.objects.exists())
        self.assertEqual(Client(enforce_csrf_checks=True).post(self.url, self.data).status_code, 403)

    def test_stolen_selection_and_bad_code_do_not_send(self):
        data = {**self.booking_details(), 'no_flight':'on'}
        foreign = Client().post(self.url, data)
        self.assertFalse(foreign.context['selection_token'])
        code = self.challenge(data)
        self.client.post(self.url, {**data, 'verification_code': code+'1'})
        self.client.post(self.url, {**data, 'verification_code': code, 'email':'other@example.com'})
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(Quote.objects.count(), self.before)

    def test_offer_once_owner_notice_and_statistics(self):
        data = self.selection()
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(self.url, data)
        self.assertEqual(result.status_code, 302)
        self.assertTrue(result.url.startswith(self.url+'?sent='))
        self.assertTrue(self.client.get(result.url).context['offer_sent'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('/customer-booking/', mail.outbox[0].body)
        self.assertEqual(mail.outbox[-1].to, ['owner@example.com'])
        self.assertIsNone(WebsiteQuoteSubmission.objects.get().quote.created_by_user_id)
        self.assertEqual(WebsiteQuoteSubmission.objects.get().owner_notice, 'SENT')
        self.assertEqual(Client().get(result.url).context['offer_sent'], False)
        self.assertEqual(self.report()['sent'], 1)

    def test_return_to_two_emailed_options_and_book_one(self):
        second = pilot.VehicleGroup.objects.get(pk=self.group.pk)
        second.pk = None
        second.group_code = 'ALT'
        second.save()
        self.comparison.vehicle_groups.add(second)
        pilot.WebsiteVehicleGroup.objects.create(category=self.category, vehicle_group=second)
        for rate in pilot.VehicleRate.objects.filter(vehicle_group=self.group):
            rate.pk = None
            rate.vehicle_group = second
            rate.save()
        data = self.selection()
        data['selected_options'].append(str(second.pk))
        invalid = self.client.post(self.url, {**data, 'action': 'choose'})
        self.assertContains(invalid, invalid.context['copy']['one_for_booking'])
        self.assertIsNone(invalid.context['booking_choice'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        quote = WebsiteQuoteSubmission.objects.get().quote
        resume = self.client.get(self.url + f'?resume={quote.pk}')
        order = {'action': 'send_booking', 'selection': resume.context['selection_token'],
                 'selected_options': [str(self.group.pk)], 'email': 'renter@example.com',
                 'phone': '972-52-0000000+', 'driver_count': 1, 'driver_1_name': 'Test Driver',
                 'consent': 'on', 'no_flight': 'on', 'address': ''}
        prompt = self.client.post(self.url, order)
        self.assertContains(prompt, 'name="verification_code"')
        self.assertFalse(Booking.objects.exists())
        order['verification_code'] = re.search(r'\b[0-9]{6}\b', mail.outbox[-1].body)[0]
        result = self.client.post(self.url, order)
        self.assertEqual(result.status_code, 302, result.context and result.context.get('notice'))
        self.assertEqual(quote.options.filter(is_included=True).count(), 2)
        self.assertEqual(Quote.objects.count(), self.before + 1)
        self.assertEqual(CustomerBookingLink.objects.get(quote=quote).booking_id, Booking.objects.get().pk)
        self.assertEqual(self.report()['waiting'], 1)

    def report(self):
        url = reverse('quotes:website_report')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        totals = response.context['totals']
        self.assertEqual(totals['calculations'], 1)
        self.assertEqual(totals['requests'], 1)
        return totals

    def test_review_only_does_not_send_supplier_order(self):
        data = {**self.booking_details(action='review'), 'no_flight':'on'}
        self.assertEqual(self.client.post(self.url,data).status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(CustomerBookingLink.objects.get().state, 'OWNER_REVIEW')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(mail.outbox[-1].to, ['owner@example.com'])
        self.assertEqual(self.report()['reviews'], 1)

    def test_direct_order_is_deduplicated_and_has_no_operator_identity(self):
        data = {**self.booking_details(), 'no_flight':'on'}
        data['verification_code'] = self.challenge(data)
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(self.url, data).url, response.url)
        order = Booking.objects.get()
        self.assertIsNone(order.created_by_employee_id)
        self.assertIsNone(order.created_by_user_id)
        self.assertEqual(order.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(self.report()['waiting'], 1)

    def test_no_price_and_honeypot(self):
        self.assertEqual(self.client.post(self.url, {**self.data, 'contact_fax':'spam'}).status_code, 429)
        self.client.post(self.url,{**self.data,'passengers':8})
        self.assertFalse(WebsiteQuoteSubmission.objects.get().has_prices)
        self.assertFalse(mail.outbox)

    def test_rate_limit_is_shared(self):
        from .website_access import allow
        self.assertTrue(allow('test', 'recipient', 1, 60))
        self.assertFalse(allow('test', 'recipient', 1, 60))
        self.assertTrue(allow('test', 'other', 1, 60))

    def test_verification_mail_failure_is_visible(self):
        with patch('quotes.website_access.send_mail', side_effect=OSError):
            response = self.client.post(self.url, {**self.booking_details(), 'no_flight':'on'})
        self.assertTrue(response.context['verification']['error'])
        self.assertEqual(Quote.objects.count(), self.before)

    def test_guest_quote_link_opens_in_another_browser_and_keeps_guest_origin(self):
        data = self.selection()
        self.client.post(self.url, data)
        link = CustomerBookingLink.objects.get()
        url = reverse('quotes:customer_booking', args=[pilot.secret(link), link.quote.options.get().pk])
        first = Client().get(url)
        self.assertEqual(first.status_code, 200)
        self.assertNotContains(first, '/website-quote/pilot/')
        self.assertNotEqual(first.context['status'], 'blocked')
        self.assertContains(first, first.context['website']['copy']['no_card'])
        self.assertContains(first, first.context['website']['copy']['flight_requirement'])
        self.assertNotContains(first, 'name="verification_code"')

    def test_customer_sees_payment_and_code_explanation_before_sending(self):
        for lang in ('he', 'en'):
            url = self.url + '?lang=' + lang
            start = self.client.get(url)
            wording = start.context['copy']
            self.assertContains(start, wording['no_card'])
            self.assertContains(start, wording['process'])
            prices = self.client.post(url, self.data)
            self.assertNotContains(prices, wording['verify_first'])
            details = self.client.post(url, {'action':'choose', 'selection':prices.context['selection_token'],
                                             'selected_options':[str(self.group.pk)]})
            self.assertContains(details, wording['verify_first'])
            self.assertContains(details, wording['no_card'])
            self.assertContains(details, wording['request_code'])
            flight = details.context['booking_form'].fields['flight']
            self.assertIn(wording['flight_requirement'], flight.label)
            self.assertNotIn(details.context['booking_labels']['field_conditional'], flight.label)
        self.assertFalse(mail.outbox)

    def test_unverified_inquiries_are_still_limited(self):
        with patch('quotes.website_quote_pilot.allow_unverified_request', return_value=False):
            for data in (self.selection(), {**self.booking_details(action='review'), 'no_flight':'on'}):
                result = self.client.post(self.url, data)
                self.assertContains(result, result.context['copy']['request_limit'])
        self.assertFalse(mail.outbox)
        self.assertEqual(Quote.objects.count(), self.before)

    def test_invalid_driver_never_sends_a_code_or_saves_order(self):
        data = {**self.booking_details(), 'driver_2_name':'שם בעברית', 'no_flight':'on'}
        response = self.client.post(self.url, data)
        self.assertIn('driver_2_name', response.context['booking_form'].errors)
        self.assertFalse(mail.outbox)
        self.assertFalse(Booking.objects.exists())

    def test_code_attempt_limit_blocks_even_correct_code(self):
        data = {**self.booking_details(), 'no_flight':'on'}
        code = self.challenge(data)
        for _ in range(5):
            self.client.post(self.url, {**data,'verification_code':'wrong'})
        response = self.client.post(self.url, {**data,'verification_code':code})
        self.assertTrue(response.context['verification']['error'])
        self.assertEqual(Quote.objects.count(), self.before)

    def test_report_explains_each_metric_and_period(self):
        self.client.force_login(self.user)
        for days in ('7', '30', '90', 'all'):
            response = self.client.get(reverse('quotes:website_report'), {'days': days})
            self.assertContains(response, 'class="report-help report-metric"', count=7)
            self.assertContains(response, 'по дате расчёта')
            self.assertContains(response, 'это одно обращение')
            self.assertContains(response, 'сейчас ждут подтверждения')
            self.assertContains(response, '<span aria-hidden="true">?</span>', count=8)

    def test_staff_pilot_excluded_from_public_report(self):
        self.client.force_login(self.user)
        self.url = reverse('quotes:website_quote_pilot')
        self.assertEqual(self.client.post(self.url,self.selection()).status_code,302)
        response = self.client.get(reverse('quotes:website_report'))
        self.assertEqual(response.context['totals']['calculations'],0)
        self.assertEqual(response.context['totals']['sent'],0)
