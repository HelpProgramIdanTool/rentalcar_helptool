from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from django.core import mail
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from . import test_manual as manual_tests
from .models import Booking, BookingAmendment
from suppliers.models import (
    AnalyticsCity, OfferCity, PriceDayRange, PriceList, PriceSeason, Supplier,
    SupplierExtra, SupplierExtraRate, SupplierLocation, VehicleGroup, VehicleRate,
)


class LegacyHandoverTests(SimpleTestCase):
    def test_airport_directions_keep_their_text(self):
        from .geography import Places
        from .manual import _legacy_handover
        city = SimpleNamespace(pk=1, name='TEST CITY', label='TEST CITY',
                               country='Poland', aliases=['Example'])
        places = Places([city])
        address = 'Example Airport, meeting point 2'
        fields = _legacy_handover(f'1/10/26, 10:00, {address}', places, 'pickup')
        self.assertEqual(fields, {'city': city.name, 'country': city.country,
                                 'service': 'AIRPORT', 'address': address})


class AmendmentMessageTests(SimpleTestCase):
    def test_price_guard_checks_components_reviewed_total_and_warning(self):
        from decimal import Decimal
        from types import SimpleNamespace
        from .message_content import booking_price_error
        booking=SimpleNamespace(vehicle_price_gross=Decimal(300),manual_adjustment_amount=Decimal(0),
            subagent_price_adjustment_amount=Decimal(0),total_price_gross=Decimal(400),currency='PLN',
            source_quote_snapshot={'total':'400','currency':'PLN'})
        extra=SimpleNamespace(included_in_total=True,calculation_complete=True,calculated_price_gross=Decimal(100))
        self.assertEqual(booking_price_error(booking,extras=[extra]),'')
        booking.total_price_gross=Decimal(300)
        self.assertTrue(booking_price_error(booking,extras=[extra]))
        booking.total_price_gross=Decimal(400)
        booking.source_quote_snapshot['total']='500'
        self.assertTrue(booking_price_error(booking,extras=[extra]))
        booking.source_quote_snapshot['total']='400'
        self.assertTrue(booking_price_error(booking,extras=[extra],body='Total: 400 [please verify breakdown]'))
        extra.calculation_complete=False
        self.assertTrue(booking_price_error(booking,extras=[extra]))

    def test_changed_line_is_highlighted_and_untrusted_text_is_escaped(self):
        from .amendments import message
        item=message('UPDATE','test@example.test','UPDATE ORDER TEST',
                     'Unchanged\nFlight <script>TEST</script>', 'Unchanged\nOld flight')
        self.assertIn('Unchanged<br>',item['html'])
        self.assertIn('<u>Flight &lt;script&gt;TEST&lt;/script&gt;</u>',item['html'])
        self.assertNotIn('<script>',item['html'])

    def test_new_order_does_not_highlight_every_line_as_changed(self):
        from .amendments import message
        item=message('NEW','test@example.test','NEW ORDER','TEST DRIVER\nTEST CAR')
        self.assertNotIn('<strong',item['html'])

    def test_supplier_note_starts_the_update_and_keeps_text_safe_in_html(self):
        from .amendments import amendment_email_content, message

        item = message('UPDATE', 'test@example.test', 'UPDATE TEST', 'TEST BOOKING DETAILS')
        self.assertEqual(amendment_email_content(item), (item['body'], item['html']))
        item['supplier_note'] = 'TEST <payment link>\nTEST SECOND LINE'
        body, html = amendment_email_content(item)
        self.assertEqual(body, item['supplier_note'] + '\n\n' + item['body'])
        self.assertIn('background:#fff3cd', html)
        self.assertIn('<strong>TEST &lt;payment link&gt;<br>TEST SECOND LINE</strong>', html)
        self.assertTrue(html.endswith(item['html']))


class AmendmentTests(TestCase):
    def test_agreed_total_preserves_original_tariff_reference_on_amendment(self):
        self.supplier.customer_conditions = {'preserve_booking_tariff': True}
        self.supplier.save(update_fields=['customer_conditions'])
        original_list = self.rate.season.price_list
        original_list.status = PriceList.Status.ARCHIVED
        original_list.save(update_fields=['status'])
        self.rate.is_active = False
        self.rate.save(update_fields=['is_active'])

        amendment, _ = self.prepare(agreed_total_gross='420.50', return_date='2026-10-05')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.total_price_gross, Decimal('420.50'))
        self.assertIsNone(self.booking.vehicle_rate_id)
        self.assertEqual(self.booking.price_list_version_snapshot, original_list.version)
        self.assertIn('=420.5 PLN', amendment.messages[0]['body'])
        self.assertEqual(self.client.get(self.url).context['form']['agreed_total_gross'].value(), Decimal('420.50'))

    def test_supplier_price_protection_keeps_original_tariff_on_amendment(self):
        self.supplier.customer_conditions = {'preserve_booking_tariff': True}
        self.supplier.save(update_fields=['customer_conditions'])
        original_rate = self.booking.vehicle_rate
        original_total = self.booking.total_price_gross
        original_list = original_rate.season.price_list
        original_list.status = 'ARCHIVED'
        original_list.save(update_fields=['status'])
        newer = PriceList.objects.create(supplier=self.supplier,name='TEST NEW',version='NEW-TEST',
            effective_from=date(2026,9,1),status='ACTIVE')
        season = PriceSeason.objects.create(price_list=newer,season_code='ALL',season_name='TEST',rental_date_from=date(2026,1,1))
        days = PriceDayRange.objects.create(price_list=newer,range_code='ALL',label='TEST',days_from=1)
        VehicleRate.objects.create(season=season,day_range=days,vehicle_group=self.group,daily_rate_gross=900)
        self.prepare(flight_number='TEST-PRICE-PROTECTED')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.vehicle_rate_id, original_rate.pk)
        self.assertEqual(self.booking.total_price_gross, original_total)

    def test_imported_order_recovers_tariff_by_booking_date_and_saves_it_after_review(self):
        self.supplier.customer_conditions = {'preserve_booking_tariff': True}
        self.supplier.save(update_fields=['customer_conditions'])
        original_rate = self.booking.vehicle_rate
        original_list = original_rate.season.price_list
        original_list.status = PriceList.Status.ARCHIVED
        original_list.save(update_fields=['status'])
        current_list = PriceList.objects.create(supplier=self.supplier, name='TEST CURRENT', version='CURRENT',
            effective_from=date(2026, 9, 15), status=PriceList.Status.ACTIVE)
        season = PriceSeason.objects.create(price_list=current_list, season_code='ALL', season_name='TEST', rental_date_from=date(2026, 9, 15))
        days = PriceDayRange.objects.create(price_list=current_list, range_code='ALL', label='TEST', days_from=1)
        VehicleRate.objects.create(season=season, day_range=days, vehicle_group=self.group, daily_rate_gross=200)
        Booking.objects.filter(pk=self.booking.pk).update(
            created_at=datetime(2026, 9, 10, 10, tzinfo=timezone.utc),
            vehicle_group=None, vehicle_rate=None, price_list_version_snapshot='',
            vehicle_daily_rate_gross_snapshot=None, source_quote_snapshot={'historical_import': {'batch_id': 'TEST'}},
        )

        data = {**self.data, 'return_date': '2026-10-06'}
        review = self.client.post(self.url, data)
        self.assertIsNotNone(review.context['review_token'], review.context['form'].errors)
        self.assertEqual(review.context['result']['vehicle_rate'].pk, original_rate.pk)
        self.assertEqual(review.context['result']['total'], 500)
        self.assertContains(review, f'Версия прайса — {original_list.version}')
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.vehicle_rate_id)
        self.assertEqual(self.booking.total_price_gross, 300)

        accepted = self.client.post(self.url, {**data, 'action': 'create', 'confirm_price': 'yes',
            'review_token': review.context['review_token']})
        self.assertEqual(accepted.status_code, 302)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.price_list_version_snapshot, original_list.version)
        self.assertEqual(self.booking.vehicle_rate_id, original_rate.pk)
        self.assertEqual(self.booking.total_price_gross, 500)
        self.assertEqual(len(mail.outbox), 0)

    def test_saved_city_survives_blank_supplier_location_city(self):
        from suppliers.models import SupplierLocation
        location = SupplierLocation.objects.create(supplier=self.supplier,
            location_code='TEST-EMPTY-CITY', location_name='TEST BRANCH', city='', location_type='BRANCH')
        self.booking.pickup_location = location
        self.booking.return_location = location
        self.booking.save()
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_city'].value(), self.data['pickup_city'])
        self.assertEqual(form['return_city'].value(), self.data['pickup_city'])
        self.booking.source_quote_snapshot = {}
        self.booking.save()
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_city'].value(), self.data['pickup_city'])
        self.assertEqual(form['return_city'].value(), self.data['pickup_city'])

    def test_repeated_edit_keeps_cities_and_services(self):
        for iteration in range(2):
            form = self.client.get(self.url).context['form']
            for side in ('pickup', 'return'):
                self.assertEqual(form[f'{side}_city'].value(), self.data[f'{side}_city'])
                self.assertEqual(form[f'{side}_service'].value(), self.data[f'{side}_service'])
            self.prepare(flight_number=f'TEST-{iteration}')

    def test_edit_restores_seats_from_legacy_review_request(self):
        from suppliers.models import SupplierExtra, SupplierExtraRate
        from .models import BookingExtra
        extra = SupplierExtra.objects.create(supplier=self.supplier, extra_code='CHILD_SEAT', name='TEST SEAT')
        rate = SupplierExtraRate.objects.create(extra=extra, calculation_type='PER_RENTAL', amount_gross=10, valid_from='2026-01-01')
        BookingExtra.objects.create(booking=self.booking, extra=extra, rate=rate, quantity=2)
        saved = dict(self.booking.source_quote_snapshot)
        saved['request'] = {**saved.get('request', {}),
            'child_seat_1_age':'4', 'child_seat_1_height':'101',
            'child_seat_2_type_number':'TEST BOOSTER'}
        Booking.objects.filter(pk=self.booking.pk).update(child_seat_details=[], source_quote_snapshot=saved)
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['child_seat_1_age'].value(), '4')
        self.assertEqual(form['child_seat_1_height'].value(), '101')
        self.assertEqual(form['child_seat_2_type_number'].value(), 'TEST BOOSTER')
        saved['request'] = {'child_seat_details':[{'height':'111'}, {'type_number':'SNAPSHOT TYPE'}]}
        Booking.objects.filter(pk=self.booking.pk).update(source_quote_snapshot=saved)
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['child_seat_1_height'].value(), '111')
        self.assertEqual(form['child_seat_2_type_number'].value(), 'SNAPSHOT TYPE')
        Booking.objects.filter(pk=self.booking.pk).update(child_seat_details=[{'age':'6'}, {'type_number':'CURRENT TYPE'}])
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['child_seat_1_age'].value(), '6')
        self.assertEqual(form['child_seat_2_type_number'].value(), 'CURRENT TYPE')
        self.assertEqual(len(mail.outbox), 0)
    def test_edit_keeps_existing_supplier_and_vehicle_selected(self):
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['supplier'].value(), self.booking.supplier_id)
        self.assertEqual(form['vehicle_group'].value(), self.booking.vehicle_group_id)
        self.assertInHTML(f'<option value="{self.booking.supplier_id}" selected>{self.booking.supplier}</option>', str(form['supplier']))

    def test_edit_keeps_retired_current_supplier_and_group_visible(self):
        Supplier.objects.filter(pk=self.booking.supplier_id).update(status='INACTIVE')
        VehicleGroup.objects.filter(pk=self.booking.vehicle_group_id).update(is_active=False, show_in_offers=False)
        response = self.client.get(self.url)
        form = response.context['form']
        self.assertTrue(form.fields['supplier'].queryset.filter(pk=self.booking.supplier_id).exists())
        self.assertTrue(form.fields['vehicle_group'].queryset.filter(pk=self.booking.vehicle_group_id).exists())
        self.assertIn(f'value="{self.booking.supplier_id}" selected', str(form['supplier']))
        self.assertIn(f'value="{self.booking.vehicle_group_id}" selected', str(form['vehicle_group']))
        self.assertEqual(len(mail.outbox), 0)

    def test_edit_preserves_legacy_pickup_and_return_places_without_address_fields(self):
        Booking.objects.filter(pk=self.booking.pk).update(
            pickup_location=None, return_location=None,
            pickup_address='', return_address='', source_quote_snapshot={},
            pickup_location_text='TEST PICKUP AIRPORT TERMINAL',
            return_location_text='TEST RETURN HOTEL STREET 42')
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_address'].value(), 'TEST PICKUP AIRPORT TERMINAL')
        self.assertEqual(form['return_address'].value(), 'TEST RETURN HOTEL STREET 42')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.pickup_address, '')
        self.assertEqual(self.booking.status, 'CONFIRMED')
        self.assertEqual(len(mail.outbox), 0)

    def test_imported_airports_and_flight_fill_separate_fields_and_survive_resaving(self):
        airports = {}
        for side, city, alias, terminal in (
            ('pickup', 'TEST START', 'STARTTOWN', 'Starttown Airport'),
            ('return', 'TEST END', 'ENDTOWN', 'Endtown Example Airport'),
        ):
            OfferCity.objects.create(name=city, label=city, country='Poland', cross_border_required=False)
            AnalyticsCity.objects.create(name=city, label=city, country='Poland', aliases=[alias])
            airports[side] = SupplierLocation.objects.create(
                supplier=self.supplier, location_code=side, location_name=terminal,
                city=city, location_type='AIRPORT', address='TEST TERMINAL STREET',
            )
        airport_fee = SupplierExtra.objects.create(supplier=self.supplier,
            extra_code='AIRPORT_FEE', name='TEST AIRPORT FEE')
        SupplierExtraRate.objects.create(extra=airport_fee, valid_from='2026-01-01',
            calculation_type='PER_RENTAL', amount_gross=50)
        pickup = '1/10/26, 10:00, Starttown Airport xy1234a'
        returned = '4/10/26, 10:00, Endtown Example Airport'
        raw = {'B': pickup, 'C': returned}
        Booking.objects.filter(pk=self.booking.pk).update(
            pickup_location=None, return_location=None, pickup_address='', return_address='',
            pickup_location_text=pickup, return_location_text=returned, flight_number='',
            source_quote_snapshot={'historical_import': {'raw': raw}},
        )

        expected = dict(pickup_city='TEST START', return_city='TEST END',
                        pickup_service='AIRPORT', return_service='AIRPORT',
                        pickup_address='', return_address='', flight_number='XY 1234A')
        form = self.client.get(self.url).context['form']
        for name, value in expected.items():
            self.assertEqual(form[name].value(), value, name)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.pickup_location_text, pickup)
        self.assertEqual(self.booking.flight_number, '')

        self.prepare(**{name: form[name].value() for name in expected})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.pickup_location, airports['pickup'])
        self.assertEqual(self.booking.return_location, airports['return'])
        self.assertEqual(self.booking.source_quote_snapshot['historical_import']['raw'], raw)
        saved = self.booking.source_quote_snapshot['request']
        reopened = self.client.get(self.url).context['form']
        for name, value in expected.items():
            self.assertEqual(saved[name], value, name)
            self.assertEqual(reopened[name].value(), value, name)
        self.assertEqual(len(mail.outbox), 0)

    def test_imported_hotel_near_airport_keeps_its_address(self):
        city = 'TEST TOWN'
        OfferCity.objects.create(name=city, label=city, country='Poland')
        AnalyticsCity.objects.create(name=city, label=city, country='Poland')
        address = 'Test Town Airport Hotel, Test Street 17'
        Booking.objects.filter(pk=self.booking.pk).update(
            pickup_location=None, pickup_address='', pickup_location_text='',
            source_quote_snapshot={'historical_import': {'raw': {'B': f'1/10/26, 10:00, {address}'}}},
        )
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_city'].value(), city)
        self.assertEqual(form['pickup_service'].value(), 'ADDRESS')
        self.assertEqual(form['pickup_address'].value(), address)
        self.assertEqual(form['flight_number'].value(), '')

    def test_edit_prefers_current_addresses_over_old_snapshot_and_keeps_saved_fallback(self):
        saved = {'pickup_address':'TEST OLD PICKUP', 'return_address':'TEST SAVED RETURN'}
        Booking.objects.filter(pk=self.booking.pk).update(
            pickup_location=None, return_location=None,
            pickup_address='TEST CURRENT PICKUP', return_address='',
            source_quote_snapshot={'request':saved})
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_address'].value(), 'TEST CURRENT PICKUP')
        self.assertEqual(form['return_address'].value(), 'TEST SAVED RETURN')

    def test_edit_restores_address_after_structured_place_label(self):
        from .manual import ManualBookingForm
        service_label = dict(ManualBookingForm.SERVICE_CHOICES)['ADDRESS']
        Booking.objects.filter(pk=self.booking.pk).update(
            pickup_location=None, pickup_address='', source_quote_snapshot={},
            pickup_location_text=f'TEST CITY — {service_label}: TEST HOTEL STREET 17')
        form = self.client.get(self.url).context['form']
        self.assertEqual(form['pickup_city'].value(), 'OTHER')
        self.assertEqual(form['pickup_other_city'].value(), 'TEST CITY')
        self.assertEqual(form['pickup_service'].value(), 'ADDRESS')
        self.assertEqual(form['pickup_address'].value(), 'TEST HOTEL STREET 17')

    def test_edited_update_is_saved_sent_exactly_and_cannot_be_silently_regenerated(self):
        amendment,url=self.prepare(flight_number='TEST')
        original=amendment.messages[0]['body']
        edited=original+'\nTEST-OPERATOR-NOTE <script>not executable</script>'
        self.client.post(url,{'message_index':'0','action':'save_text','body':edited})
        amendment.refresh_from_db()
        self.assertEqual(amendment.messages[0]['body'],edited)
        self.assertNotIn('<script>',amendment.messages[0]['html'])
        self.assertContains(self.client.get(url),'TEST-OPERATOR-NOTE')
        response=self.client.post(self.url,{**self.data,'flight_number':'CHANGED'})
        token=response.context['review_token']
        self.client.post(self.url,{**self.data,'flight_number':'CHANGED','action':'create','confirm_price':'yes','review_token':token})
        amendment.refresh_from_db()
        self.assertEqual(amendment.messages[0]['body'],edited)
        self.client.post(url,{'message_index':'0','recipient':'test@example.test'})
        self.assertEqual(mail.outbox[-1].body,edited)
        self.assertEqual(self.booking.supplier_deliveries.latest('pk').body,edited)

    def test_save_supplier_note_keeps_it_with_the_same_update_after_recalculation(self):
        amendment, url = self.prepare(flight_number='FIRST FLIGHT')
        token = amendment.messages[0]['token']
        note = 'TEST PAYMENT REQUEST\nTEST SECOND LINE'
        draft = {'message_index': '0', 'action': 'save_supplier_note', 'supplier_note': note}
        self.assertContains(self.client.get(url), 'name="supplier_note"')
        self.client.post(url, {**draft, 'message_token': token})
        amendment.refresh_from_db()
        self.assertEqual(amendment.messages[0]['supplier_note'], note)
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(self.client.get(url), '<strong>TEST PAYMENT REQUEST<br>TEST SECOND LINE</strong>')

        revised, _ = self.prepare(flight_number='REVISED FLIGHT')
        self.assertEqual(revised.pk, amendment.pk)
        self.assertEqual(revised.messages[0]['supplier_note'], note)
        self.client.post(url, {'message_index': '0', 'action': 'send', 'message_token': token,
                               'supplier_note': 'TEST STALE NOTE', 'recipient': 'test@example.test'})
        revised.refresh_from_db()
        self.assertEqual(revised.messages[0]['supplier_note'], note)
        self.assertEqual(len(mail.outbox), 0)

        self.client.post(url, {**draft, 'supplier_note': '   '})
        revised.refresh_from_db()
        self.assertEqual(revised.messages[0]['supplier_note'], '')
        self.assertNotContains(self.client.get(url), 'TEST PAYMENT REQUEST')

    def test_send_update_uses_the_note_entered_without_a_separate_save(self):
        amendment, url = self.prepare(flight_number='TEST UPDATE FLIGHT')
        note = 'TEST REQUEST A PAYMENT LINK'
        original_body = amendment.messages[0]['body']
        payload = {'message_index': '0', 'message_token': amendment.messages[0]['token'],
                   'action': 'send', 'recipient': 'test@example.test', 'supplier_note': note}
        self.client.post(url, payload)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].body, note + '\n\n' + original_body)
        self.assertIn(f'<strong>{note}</strong>', mail.outbox[0].alternatives[0].content)
        self.assertEqual(self.booking.supplier_deliveries.get().body, mail.outbox[0].body)
        self.client.post(url, {**payload, 'action': 'save_supplier_note', 'supplier_note': 'TEST AFTER SEND'})
        self.client.post(url, payload)
        amendment.refresh_from_db()
        self.assertEqual(amendment.messages[0]['supplier_note'], note)
        self.assertEqual(len(mail.outbox), 1)
        sent = self.client.get(url)
        self.assertContains(sent, f'<strong>{note}</strong>')
        self.assertNotContains(sent, 'name="supplier_note"')

    def test_confirmed_imported_amendment_updates_total_and_keeps_original_evidence(self):
        original = self.booking.total_price_gross
        imported = {'batch_id':'TEST-IMPORT','raw':{'amount':'TEST-ORIGINAL'}}
        snapshot = {**self.booking.source_quote_snapshot,'historical_import':imported}
        Booking.objects.filter(pk=self.booking.pk).update(source_quote_snapshot=snapshot)
        self.booking.refresh_from_db()
        amendment,url = self.prepare(return_date='2026-10-06')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.rental_days,5)
        self.assertEqual(self.booking.total_price_gross,500)
        self.assertEqual(self.booking.source_quote_snapshot['historical_import'],imported)
        self.assertEqual(amendment.before['fields']['total_price_gross'],str(original))
        self.assertEqual(amendment.after['fields']['total_price_gross'],'500.00')
        self.assertIn('5x100=500 PLN',amendment.messages[0]['body'])
        self.assertNotIn('please verify breakdown',amendment.messages[0]['body'])

    def test_old_inconsistent_update_is_blocked_before_sending_or_manual_marking(self):
        amendment,url = self.prepare(flight_number='TEST')
        amendment.messages[0]['body'] += '\nTotal: 300 PLN [please verify breakdown]'
        amendment.save(update_fields=['messages'])
        for action in ('send','manual'):
            self.client.post(url,{'message_index':'0','action':action,'recipient':'test@example.test'})
            amendment.refresh_from_db()
            self.assertEqual(amendment.messages[0]['status'],'DRAFT')
        self.assertEqual(len(mail.outbox),0)
        self.assertFalse(self.booking.supplier_deliveries.exists())

    def test_ordinary_imported_total_recalculation_remains_protected(self):
        from decimal import Decimal
        Booking.objects.filter(pk=self.booking.pk).update(source_quote_snapshot={'historical_import':{'batch_id':'TEST'}},total_price_gross=Decimal('123'))
        self.booking.refresh_from_db()
        self.booking.recalculate_totals()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.total_price_gross,123)

    def test_manual_update_phone_does_not_send_and_confirmation_is_explicit(self):
        amendment,url=self.prepare(flight_number='TEST-PHONE-UPDATE')
        response=self.client.get(url)
        self.assertContains(response,'value="manual"')
        payload={'message_index':'0','recipient':'test@example.test','action':'manual','contact_method':'PHONE',
                 'supplier_note':'TEST VERBAL REQUEST'}
        self.client.post(url,payload)
        self.booking.refresh_from_db(); amendment.refresh_from_db()
        self.assertEqual(self.booking.status,'UPDATE_PENDING')
        self.assertEqual(amendment.messages[0]['status'],'MANUAL')
        self.assertEqual(amendment.messages[0]['contact_method'],'PHONE')
        self.assertTrue(self.booking.supplier_deliveries.get().body.startswith('TEST VERBAL REQUEST\n\n'))
        self.assertEqual(len(mail.outbox),0)
        self.client.post(url,payload)
        self.assertEqual(self.booking.supplier_deliveries.count(),1)
        second,url=self.prepare(flight_number='TEST-PHONE-CONFIRMED')
        self.client.post(url,{**payload,'supplier_confirmed':'yes'})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'CONFIRMED')
        self.assertEqual(len(mail.outbox),0)

    def test_cancellation_draft_then_send_cancels_once(self):
        url = reverse('quotes:cancel_booking', args=[self.booking.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertFalse(BookingAmendment.objects.exists())
        response = self.client.post(url)
        amendment = BookingAmendment.objects.get()
        self.assertEqual(amendment.messages[0]['subject'], 'CANCEL ORDER OLD-123')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, 'CONFIRMED')
        self.assertEqual(len(mail.outbox), 0)
        payload={'message_index':'0','recipient':'test@example.test'}
        self.client.post(response.url, payload)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, 'CANCELLED')
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(response.url, payload)
        self.assertEqual(len(mail.outbox), 1)

    def test_manual_cancellation_does_not_send_mail(self):
        url = self.client.post(reverse('quotes:cancel_booking', args=[self.booking.pk])).url
        self.client.post(url, {'message_index':'0','action':'manual','recipient':'test@example.test'})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, 'CANCELLED')
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(self.booking.supplier_deliveries.filter(status='MANUAL').exists())

    @patch('bookings.amendments.EmailMultiAlternatives.send', side_effect=OSError('test failure'))
    def test_failed_cancellation_keeps_order_confirmed(self, send):
        url = self.client.post(reverse('quotes:cancel_booking', args=[self.booking.pk])).url
        self.client.post(url, {'message_index':'0','recipient':'test@example.test'})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, 'CONFIRMED')
        self.assertTrue(self.booking.supplier_deliveries.filter(status='FAILED').exists())

    def setUp(self):
        manual_tests.ManualBookingTests.setUp(self)
        response = self.client.post(self.url, self.data)
        self.client.post(self.url, {**self.data, 'action':'create', 'confirm_price':'yes',
                                  'review_token':response.context['review_token']})
        self.booking = Booking.objects.get()
        Booking.objects.filter(pk=self.booking.pk).update(status='CONFIRMED', supplier_booking_number='OLD-123')
        self.booking.refresh_from_db()
        self.url = reverse('quotes:edit_booking', args=[self.booking.pk])

    def prepare(self, **changes):
        data = {**self.data, **changes}
        response = self.client.post(self.url, data)
        self.assertIsNotNone(response.context['review_token'], response.context['form'].errors)
        response = self.client.post(self.url, {**data, 'action':'create', 'confirm_price':'yes',
            'review_token': response.context['review_token']})
        self.assertEqual(response.status_code, 302)
        return BookingAmendment.objects.latest('pk'), response.url

    def second_supplier(self):
        supplier = Supplier.objects.create(supplier_code='TEST-B',supplier_name='SECOND TEST',booking_email='new@example.test')
        group = VehicleGroup.objects.create(supplier=supplier,group_code='B',group_name='SECOND CAR',deposit_amount=200)
        group.comparison_classes.set(self.group.comparison_classes.all())
        price = PriceList.objects.create(supplier=supplier,name='TEST',version='TEST',effective_from='2026-01-01',status='ACTIVE')
        season = PriceSeason.objects.create(price_list=price,season_code='ALL',season_name='TEST',rental_date_from='2026-01-01')
        days = PriceDayRange.objects.create(price_list=price,range_code='ALL',label='TEST',days_from=1)
        VehicleRate.objects.create(season=season,day_range=days,vehicle_group=group,daily_rate_gross=200)
        return supplier,group

    def test_prefilled_page_and_detail_link(self):
        response=self.client.get(self.url)
        self.assertEqual(response.context['form']['customer_name'].value(),'Test Customer')
        self.assertEqual(response.context['form']['driver_1_name'].value(),'Test Driver')
        self.assertEqual(response.context['form']['vehicle_group'].value(),self.group.pk)
        detail=self.client.get(reverse('quotes:booking_detail',args=[self.booking.pk]))
        self.assertContains(detail,self.url)
        self.assertNotContains(detail, f'/admin/bookings/booking/{self.booking.pk}/change/')

    def test_update_keeps_identity_and_number_and_highlights_added_flight(self):
        amendment,url=self.prepare(flight_number='TEST-FLIGHT')
        self.booking.refresh_from_db()
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(self.booking.supplier_booking_number,'OLD-123')
        self.assertEqual(self.booking.flight_number,'TEST-FLIGHT')
        self.assertEqual(amendment.messages[0]['subject'],'UPDATE ORDER OLD-123')
        self.assertIn('TEST-FLIGHT',amendment.messages[0]['html'])
        self.assertIn('<strong',amendment.messages[0]['html'])
        self.assertEqual(amendment.before['fields']['flight_number'],'')
        self.assertEqual(len(mail.outbox),0)
        response=self.client.get(url)
        self.assertContains(response,'UPDATE ORDER OLD-123')
        self.client.post(url,{'message_index':'0','recipient':'test@example.test'})
        self.client.post(url,{'message_index':'0','recipient':'test@example.test'})
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].alternatives[0].mimetype,'text/html')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'UPDATE_PENDING')

    def test_supplier_switch_prepares_independent_cancellation_and_new_order(self):
        supplier,group=self.second_supplier()
        amendment,url=self.prepare(supplier=supplier.pk,vehicle_group=group.pk)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.supplier,supplier)
        self.assertEqual(self.booking.supplier_booking_number,'')
        self.assertEqual(self.booking.total_price_gross,600)
        self.assertEqual([m['kind'] for m in amendment.messages],['CANCEL','NEW'])
        self.assertEqual(amendment.messages[0]['subject'],'CANCEL ORDER OLD-123')
        self.assertIn('Test car',amendment.messages[0]['body'])
        self.assertIn('SECOND CAR',amendment.messages[1]['body'])
        self.assertNotIn('OLD-123',amendment.messages[1]['body'])
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url,{'message_index':'1','recipient':'new@example.test'})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'WAITING_CONFIRMATION')
        self.assertEqual(self.booking.submission_email_status, '')
        with patch('bookings.amendments.EmailMultiAlternatives.send',side_effect=OSError('TEST')):
            self.client.post(url,{'message_index':'0','recipient':'old@example.test'})
        amendment.refresh_from_db()
        self.assertEqual([m['status'] for m in amendment.messages],['FAILED','SENT'])
        self.assertEqual(len(mail.outbox),1)

    def test_supplier_switch_via_booking_mail_does_not_notify_the_customer(self):
        supplier, group = self.second_supplier()
        self.prepare(supplier=supplier.pk, vehicle_group=group.pk)
        url = reverse('quotes:supplier_message', args=[self.booking.pk])
        preview = self.client.get(url).context
        fields = {key: preview[key] for key in ('recipient', 'subject', 'body', 'send_token')}
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(url, {**fields, 'action': 'send'}), url)
        self.assertEqual([message.to for message in mail.outbox], [[supplier.booking_email]])
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(self.booking.submission_email_status, '')

    def test_stale_review_cannot_overwrite_intervening_changes(self):
        review=self.client.post(self.url,self.data)
        Booking.objects.filter(pk=self.booking.pk).update(flight_number='OTHER-CHANGE')
        response=self.client.post(self.url,{**self.data,'action':'create','confirm_price':'yes',
            'review_token':review.context['review_token']})
        self.assertEqual(response.status_code,200)
        self.assertFalse(BookingAmendment.objects.exists())
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.flight_number,'OTHER-CHANGE')

    def test_other_operator_cannot_edit_or_send(self):
        from django.contrib.auth import get_user_model
        amendment,url=self.prepare(flight_number='TEST')
        self.client.force_login(get_user_model().objects.create_user(username='other'))
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.assertEqual(self.client.post(url,{'message_index':'0','recipient':'bad@example.test'}).status_code,404)

    def test_revising_unsent_switch_keeps_original_cancellation(self):
        supplier,group=self.second_supplier()
        amendment,url=self.prepare(supplier=supplier.pk,vehicle_group=group.pk)
        response=self.client.get(self.url)
        self.assertEqual(response.status_code,200)
        revised,unused=self.prepare(supplier=supplier.pk,vehicle_group=group.pk,flight_number='REVISED')
        self.assertEqual(revised.pk,amendment.pk)
        self.assertEqual(BookingAmendment.objects.count(),1)
        self.assertEqual(revised.messages[0]['subject'],'CANCEL ORDER OLD-123')
        self.assertNotIn('REVISED',revised.messages[0]['body'])
        self.assertIn('REVISED',revised.messages[1]['body'])
        self.assertEqual(len(mail.outbox),0)

    def test_failed_mail_requires_confirmation_before_retry(self):
        amendment,url=self.prepare(flight_number='TEST')
        with patch('bookings.amendments.EmailMultiAlternatives.send',side_effect=OSError('TEST')):
            self.client.post(url,{'message_index':'0','recipient':'test@example.test','supplier_note':'TEST RETRY NOTE'})
        self.client.post(url,{'message_index':'0','recipient':'test@example.test'})
        self.assertEqual(len(mail.outbox),0)
        self.client.post(url,{'message_index':'0','recipient':'test@example.test','confirm_retry':'yes'})
        self.assertEqual(len(mail.outbox),1)
        self.assertTrue(mail.outbox[0].body.startswith('TEST RETRY NOTE\n\n'))
        amendment.refresh_from_db()
        self.assertEqual(amendment.messages[0]['status'],'SENT')

    def test_version_is_visible_and_history_requires_login(self):
        from config.version import APP_VERSION
        self.assertContains(self.client.get(self.url),APP_VERSION)
        self.assertContains(self.client.get(reverse('quotes:version_history')),APP_VERSION)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('quotes:version_history')).status_code,302)
