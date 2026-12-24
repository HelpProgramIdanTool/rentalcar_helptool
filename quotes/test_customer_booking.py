import json
from decimal import Decimal
from datetime import timedelta
from pathlib import Path
from smtplib import SMTPException
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, SimpleTestCase, override_settings, Client
from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking, SupplierEmailDelivery
from bookings.customer_submission_email import load_submission_copy, send_submission_receipt
from bookings import test_quote_conversion
from suppliers.models import SupplierLocation
from .models import CustomerBookingSettings, CustomerBookingLink
from .customer_booking import prepare_offer, secret, baseline, DetailsForm, validated_calculation, blocking_reason, saved_price_rows


class ProfileValidationTests(SimpleTestCase):
    def test_driver_stepper_limits_and_seat_labels_in_both_languages(self):
        from types import SimpleNamespace
        from django.template.loader import render_to_string
        wording = json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))
        for language, marker in [('Hebrew', 'באנגלית'), ('English', 'in English')]:
            labels = wording[language]
            quote = SimpleNamespace(
                language=language, customer=SimpleNamespace(first_name='', last_name='', phone_1='', address=''),
                pickup_address='', return_address='', pickup_service='ADDRESS', return_service='CITY_BRANCH',
                driver_count=1, driver_requirements={}, extra_requests={'CHILD_SEAT': 1})
            form = DetailsForm(quote=quote, labels=labels, driver_limit=2)
            html = render_to_string('quotes/customer_booking_fields.html', {'form': form, 'labels': labels})
            self.assertIn('type="number" name="driver_count"', html)
            self.assertIn('data-step="-1"', html)
            self.assertIn('data-step="1"', html)
            self.assertIn('class="seat-fields"', html)
            self.assertEqual(html.count('class="seat-field"'), 4)
            self.assertIn(f'<strong class="booking-language">{marker}</strong>', html)
            self.assertNotIn('(<strong', html)
            self.assertNotIn(', <strong', html)
            self.assertNotIn('(<span class="booking-requirement"', html)
            self.assertIn('max="2"', str(form['driver_count']))
            for value in ('0', '3', '1.5'):
                data = DetailsForm({'driver_count': value}, quote=quote, labels=labels, driver_limit=2)
                self.assertIn('driver_count', data.errors)

    def test_booking_contacts_accept_common_phone_formats_and_an_optional_home_address(self):
        from types import SimpleNamespace

        labels = json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))['English']
        quote = SimpleNamespace(
            customer=SimpleNamespace(first_name='TEST', last_name='DRIVER', phone_1='', address=''),
            pickup_address='', return_address='', pickup_service='CITY_BRANCH', return_service='CITY_BRANCH',
            driver_count=1, driver_requirements={}, extra_requests={},
        )
        for phone, expected, address in [
            ('+48 111-222-333', '+48111222333', ''),
            ('050-000-1234', '0500001234', ''),
            ('48111222333', '48111222333', 'ul. Testowa 4, Łódź'),
            ('\u200f972‑50‑0001234+\u200f', '+972500001234', ''),
            ('(+48) 111.222.333', '+48111222333', ''),
        ]:
            with self.subTest(phone=phone, address=address):
                data = {'phone': phone, 'address': address, 'driver_1_name': 'TEST DRIVER', 'consent': 'on'}
                form = DetailsForm(data, quote=quote, labels=labels, operator_review=True)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data['phone'], expected)
                self.assertEqual(form.cleaned_data['address'], address)
                self.assertFalse(form.fields['address'].required)

    def test_child_seat_choice_validation_without_database(self):
        from types import SimpleNamespace
        from .child_seat_details import child_seat_age
        labels=json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))['English']
        quote=SimpleNamespace(customer=SimpleNamespace(first_name='TEST',last_name='DRIVER',phone_1='',address=''),
            pickup_address='',return_address='',pickup_service='CITY_BRANCH',return_service='CITY_BRANCH',driver_count=1,
            driver_requirements={},extra_requests={'CHILD_SEAT':1})
        data=dict(phone='+48123456789',address='100 TEST STREET',driver_1_name='TEST DRIVER',consent='on')
        for field,value in [('age_years','0'),('age_years','0.5'),('height','90'),('weight','12'),('type_number','#5')]:
            with self.subTest(field=field,value=value):
                form=DetailsForm({**data,'child_seat_1_'+field:value},quote=quote,labels=labels)
                self.assertTrue(form.is_valid(),form.errors)
                for suffix in ('age_years','height','weight','type_number'):
                    self.assertFalse(form.fields['child_seat_1_'+suffix].required)
        blank=DetailsForm(data,quote=quote,labels=labels)
        self.assertFalse(blank.is_valid())
        self.assertIn(labels['seat_required'],str(blank.non_field_errors()))
        for field,value in [('age_years','-1'),('height','-2'),('weight','NaN')]:
            invalid=DetailsForm({**data,'child_seat_1_type_number':'#5','child_seat_1_'+field:value},quote=quote,labels=labels)
            self.assertFalse(invalid.is_valid())
            self.assertIn('child_seat_1_'+field,invalid.errors)
        self.assertEqual(child_seat_age({'child_seat_1_age_years':Decimal('0.5')},'child_seat_1_'),'0.5 years')
        self.assertEqual(child_seat_age({'child_seat_1_age_months':'18'},'child_seat_1_'),'18 months')

    def test_saved_price_breakdown_uses_saved_values_and_hides_internal_margin(self):
        from types import SimpleNamespace
        option=SimpleNamespace(calculation_snapshot={'base':'300','subagent_adjustment':'20',
            'extras_total':'40','lines':[{'name':'TEST SEAT','price':'30'},{'name':'TEST BORDER','price':'10'}]},
            total_price_gross=Decimal('355'),manual_adjustment_amount=Decimal('-5'),manual_adjustment_label='TEST DISCOUNT')
        rows=saved_price_rows(option,{'rental_price':'TEST RENTAL FROM DATA'})
        self.assertEqual(rows,[{'label':'TEST RENTAL FROM DATA','amount':'320.00'},
            {'label':'TEST SEAT','amount':'30.00'},{'label':'TEST BORDER','amount':'10.00'},
            {'label':'TEST DISCOUNT','amount':'-5.00'}])
        for bad in ('999','NaN','Infinity'):
            option.calculation_snapshot['base']=bad
            self.assertEqual(saved_price_rows(option,{}),[])
        option.calculation_snapshot={}
        self.assertEqual(saved_price_rows(option,{}),[])

    def test_eligibility_reasons_keep_expiry_and_supplier_guards_for_cross_border(self):
        from types import SimpleNamespace
        now=timezone.now()
        quote=SimpleNamespace(valid_until=now+timedelta(days=7),pickup_datetime=now+timedelta(days=2),
            status='SENT',local_rental_branch_id=None,cross_border_requested=True,driver_count=1,created_by_user_id=1)
        link=SimpleNamespace(quote=quote,state='OPEN',revoked=False,expires_at=now+timedelta(days=7),baseline='TEST')
        option=SimpleNamespace(vehicle_group=SimpleNamespace(is_active=True,supplier_id=1),
            supplier=SimpleNamespace(status='ACTIVE'),supplier_id=1,calculation_snapshot={})
        with patch('quotes.customer_booking.baseline',return_value='TEST'):
            self.assertEqual(blocking_reason(link,option),'')
            link.expires_at=now-timedelta(seconds=1)
            self.assertEqual(blocking_reason(link,option),'expired')
            link.expires_at=now+timedelta(days=7)
            option.supplier.status='INACTIVE'
            self.assertEqual(blocking_reason(link,option),'unavailable')
            option.supplier.status='ACTIVE'
            option.calculation_snapshot={'requires_manual_booking':True}
            self.assertEqual(blocking_reason(link,option),'manual_review')

    def test_public_fields_validate_names_phone_and_driver_profile_without_database(self):
        from types import SimpleNamespace
        labels=json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))['English']
        quote=SimpleNamespace(customer=SimpleNamespace(first_name='TEST',last_name='DRIVER',phone_1='',address=''),
            pickup_address='',return_address='',pickup_service='CITY_BRANCH',return_service='CITY_BRANCH',driver_count=1,
            driver_requirements={},extra_requests={})
        data=dict(phone='+48123456789',address='100 TEST STREET',postcode='10000',driver_1_name='TEST DRIVER',
                  driver_1_age=30,driver_1_license_months=120,consent='on')
        self.assertTrue(DetailsForm(data,quote=quote,labels=labels).is_valid())
        for field,value in [('phone','123'),('driver_1_name','TEST'),('driver_1_license_months',500)]:
            form=DetailsForm({**data,field:value,'driver_1_young':'on'},quote=quote,labels=labels)
            self.assertFalse(form.is_valid(),field)
            self.assertIn(field,form.errors)


@override_settings(MAILERS={'default': {'BACKEND':'django.core.mail.backends.locmem.EmailBackend'}})
class CustomerBookingTests(TestCase):
    def test_corrected_vehicle_name_reaches_public_form_review_email_without_invalidating_link(self):
        self.cfg.email_owner_on_review = True
        self.cfg.save(update_fields=['email_owner_on_review'])
        group = self.option.vehicle_group
        group.customer_name_en = 'TEST NINE SEATS INCLUDING DRIVER'
        group.save(update_fields=['customer_name_en'])
        before = baseline(self.quote)
        self.assertContains(self.client.get(self.public_url), 'TEST NINE SEATS INCLUDING DRIVER')
        self.client.post(self.public_url, {**self.public_data,'action':'review', 'review_message':'CHECK'})
        self.assertIn('TEST NINE SEATS INCLUDING DRIVER', mail.outbox[0].body)
        self.assertEqual(before, baseline(self.quote))

    def test_summary_wording_migration_preserves_custom_values_and_enabled_state(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0044_customer_booking_summary_fields')
        self.cfg.wording['English'].pop('field_required')
        self.cfg.wording['Hebrew']['handover_address_hint']='TEST CUSTOM HINT'
        self.cfg.save()
        migration.add_wording(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['English']['field_required'],migration.ADDITIONS['English']['field_required'])
        self.assertEqual(self.cfg.wording['Hebrew']['handover_address_hint'],'TEST CUSTOM HINT')
        self.assertTrue(self.cfg.enabled)

    def test_contact_wording_migration_updates_the_old_phone_error_and_keeps_custom_copy(self):
        import importlib
        from django.apps import apps

        migration = importlib.import_module('quotes.migrations.0052_customer_booking_contact_wording')
        self.cfg.wording['English']['phone_error'] = migration.PREVIOUS_PHONE_ERRORS['English']
        self.cfg.wording['English'].pop('home_address_hint')
        self.cfg.wording['Hebrew']['phone_error'] = 'TEST CUSTOM PHONE ERROR'
        self.cfg.wording['Hebrew']['home_address_hint'] = 'TEST CUSTOM ADDRESS HINT'
        self.cfg.save(update_fields=['wording'])

        migration.update_contact_wording(apps, None)

        self.cfg.refresh_from_db()
        for key, value in migration.CONTACT_WORDING['English'].items():
            self.assertEqual(self.cfg.wording['English'][key], value)
        self.assertEqual(self.cfg.wording['Hebrew']['phone_error'], 'TEST CUSTOM PHONE ERROR')
        self.assertEqual(self.cfg.wording['Hebrew']['home_address_hint'], 'TEST CUSTOM ADDRESS HINT')
        self.assertTrue(self.cfg.enabled)

    def test_public_page_keeps_price_breakdown_and_review_email_is_short(self):
        self.quote.cross_border_requested=True
        self.quote.extra_requests={'CHILD_SEAT':1}
        self.quote.save()
        self.option.calculation_snapshot={'base':'250','extras_total':'50',
            'lines':[{'name':'TEST SEAT PRICE','price':'30'},{'name':'TEST BORDER PRICE','price':'20'}]}
        self.option.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        self.cfg.wording['English']['rental_price']='TEST RENTAL PRICE'
        self.cfg.email_owner_on_review = True
        self.cfg.save()
        page=self.client.get(self.public_url)
        for text in ('TEST RENTAL PRICE','250.00','TEST SEAT PRICE','30.00','TEST BORDER PRICE','20.00'):
            self.assertContains(page,text)
        for label in ('cross_border_as_quoted', 'deposit'):
            self.assertContains(page, self.cfg.wording['English'][label])
        self.client.post(self.public_url,{**self.public_data,'child_seat_1_height':'95','action':'review','cross_border_requested':'','review_message':'CHECK'})
        body=mail.outbox[0].body
        self.assertIn('300.00 PLN', body)
        self.assertIn(reverse('quotes:customer_review', args=[self.link.pk]), body)
        self.assertNotIn('TEST SEAT PRICE', body)
        self.assertEqual(mail.outbox[0].to,['owner@example.com'])
        self.assertFalse(Booking.objects.exists())

    def test_required_optional_labels_and_provisional_hotel_address_both_languages(self):
        for language in ('English','Hebrew'):
            self.quote.language=language
            self.quote.pickup_service='ADDRESS'
            self.quote.save()
            labels=self.cfg.wording[language]
            data={**self.public_data,'pickup_address':'hotel in Krakow'}
            form=DetailsForm(data,quote=self.quote,labels=labels)
            self.assertTrue(form.is_valid(),form.errors)
            self.assertIn(labels['field_required'],form.fields['pickup_address'].label)
            self.assertIn(labels['field_optional'],form.fields['review_message'].label)
            self.assertIn(labels['field_conditional'],form.fields['driver_1_age'].label)
            self.assertEqual(form.fields['pickup_address'].help_text,labels['handover_address_hint'])
            self.link.baseline=baseline(self.quote)
            self.link.save()
            response=self.client.get(self.public_url)
            self.assertContains(response,labels['required_fields_hint'])
            self.assertContains(response,labels['handover_address_hint'])
            self.assertContains(response,'aria-describedby="id_pickup_address_helptext"')
            missing=DetailsForm({**data,'pickup_address':''},quote=self.quote,labels=labels)
            self.assertFalse(missing.is_valid())
            self.assertIn('pickup_address',missing.errors)

    def cross_border_offer(self):
        from suppliers.models import SupplierExtra, SupplierExtraRate
        extra=SupplierExtra.objects.create(supplier=self.supplier,extra_code='CROSS_BORDER',name='TEST CROSS BORDER')
        SupplierExtraRate.objects.create(extra=extra,calculation_type='PER_RENTAL',amount_gross=10,valid_from='2026-01-01')
        self.quote.cross_border_requested=True
        self.quote.save()
        self.option.total_price_gross+=10
        self.option.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()

    def test_quoted_cross_border_reaches_form_and_sends_when_price_matches(self):
        self.cross_border_offer()
        response=self.client.get(self.public_url)
        self.assertEqual(response.context['status'],'')
        self.assertContains(response,'id="customer-details"')
        self.assertContains(response,self.cfg.wording['English']['cross_border_as_quoted'])
        self.assertEqual(self.client.post(self.public_url,self.public_data).status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,310)
        self.assertTrue(booking.source_quote_snapshot['request']['cross_border_requested'])
        self.assertTrue(booking.extras.filter(extra__extra_code='CROSS_BORDER').exists())
        self.assertEqual(len(mail.outbox),1)

    def test_child_seat_and_cross_border_together_send_once_at_saved_price(self):
        data=self.seat_offer()
        self.cross_border_offer()
        self.assertEqual(self.client.get(self.public_url).context['status'],'')
        self.assertEqual(self.client.post(self.public_url,data).status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,340)
        self.assertEqual(booking.child_seat_details[0]['age'],'1.5 years')
        self.assertTrue(booking.extras.filter(extra__extra_code='CROSS_BORDER').exists())
        self.client.post(self.public_url,data)
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),1)

    def test_cross_border_missing_tariff_still_blocks_without_email(self):
        self.quote.cross_border_requested=True
        self.quote.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        self.assertEqual(self.client.get(self.public_url).context['status'],'')
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertContains(response,self.cfg.wording['English']['blocked_calculation_review'])
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_cross_border_cannot_be_removed_by_public_payload(self):
        self.cross_border_offer()
        self.client.post(self.public_url,{**self.public_data,'cross_border_requested':'','extra_choices':[]})
        booking=Booking.objects.get()
        self.assertTrue(booking.source_quote_snapshot['request']['cross_border_requested'])
        self.assertEqual(booking.total_price_gross,310)

    def test_blocked_form_shows_expired_and_changed_reasons(self):
        self.cfg.wording['English'].update(blocked_expired='TEST EXPIRY FROM SETTINGS',blocked_changed='TEST CHANGE FROM SETTINGS')
        self.cfg.save()
        self.link.expires_at=timezone.now()-timedelta(seconds=1)
        self.link.save()
        self.assertContains(self.client.get(self.public_url),self.cfg.wording['English']['blocked_expired'])
        self.link.expires_at=timezone.now()+timedelta(days=1)
        self.link.save()
        self.option.total_price_gross+=1
        self.option.save()
        self.assertContains(self.client.get(self.public_url),self.cfg.wording['English']['blocked_changed'])

    def seat_offer(self):
        from suppliers.models import SupplierExtra, SupplierExtraRate
        extra=SupplierExtra.objects.create(supplier=self.supplier,extra_code='CHILD_SEAT',name='TEST CHILD SEAT')
        SupplierExtraRate.objects.create(extra=extra,calculation_type='PER_DAY',amount_gross=10,valid_from='2026-01-01')
        self.quote.extra_requests={'CHILD_SEAT':1}
        self.quote.save()
        self.option.total_price_gross=330
        self.option.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        return {**self.public_data,'child_seat_1_age_years':'1.5','child_seat_1_height':'80',
                'child_seat_1_weight':'12','child_seat_1_type_number':'2'}

    def test_child_seat_has_fields_and_missing_details_block_without_email(self):
        self.seat_offer()
        response=self.client.get(self.public_url)
        for field in ('age_years','height','weight','type_number'):
            self.assertContains(response,f'name="child_seat_1_{field}"')
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'invalid')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_child_seat_customer_preview_both_languages(self):
        import os
        self.seat_offer()
        for language in ('English','Hebrew'):
            self.quote.language=language
            self.quote.save()
            self.link=CustomerBookingLink.objects.get(quote=self.quote,revoked=False)
            self.link.baseline=baseline(self.quote)
            self.link.save()
            self.public_url=reverse('quotes:customer_booking',args=[secret(self.link),self.option.pk])
            response=self.client.get(self.public_url)
            self.assertContains(response,self.cfg.wording[language]['seats_title'])
            if os.environ.get('CUSTOMER_BOOKING_PREVIEW_DIR'):
                path=Path(os.environ['CUSTOMER_BOOKING_PREVIEW_DIR'])
                path.mkdir(parents=True,exist_ok=True)
                (path/(language+'-seat.html')).write_bytes(response.content)
                from .views import _quote_preview_context
                from django.template.loader import render_to_string
                html=render_to_string('quotes/quote_preview.html',_quote_preview_context(self.quote,is_email=True))
                (path/(language+'-seat-offer.html')).write_text(html,encoding='utf-8')

    def test_email_layout_has_readable_base_size_and_distinct_booking_action(self):
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        from html.parser import HTMLParser
        class Elements(HTMLParser):
            styles={}
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                for name in ('page','customer-booking-button','customer-booking-guide'):
                    if name in attrs.get('class','').split(): self.styles[name]=attrs.get('style','')
                if attrs.get('href','').startswith('mailto:'):
                    self.styles.setdefault('email_links',[]).append(attrs.get('style',''))
        document=Elements()
        document.feed(render_to_string('quotes/quote_preview.html',_quote_preview_context(self.quote,is_email=True)))
        self.assertIn('font-size:17px',document.styles['page'])
        self.assertNotIn('font-size:10px',document.styles['page'])
        import re
        size=lambda style:int(re.search(r'font-size:(\d+)px',style).group(1))
        self.assertGreaterEqual(size(document.styles['customer-booking-button']),size(document.styles['page'])+6)
        self.assertIn('width:auto',document.styles['customer-booking-button'])
        self.assertIn('table-layout:fixed',document.styles['customer-booking-guide'])
        for style in document.styles.get('email_links',[]):
            self.assertIn('max-width:100%',style)
            self.assertIn('word-wrap:break-word',style)

    def test_complete_child_seat_sends_with_saved_price_and_cannot_change_quantity(self):
        data=self.seat_offer()
        response=self.client.post(self.public_url,{**data,'child_seat_quantity':'0'})
        self.assertEqual(response.status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,330)
        self.assertEqual(booking.extras.get().quantity,1)
        self.assertEqual(booking.child_seat_details,[{'age':'1.5 years','height':'80','weight':'12','type_number':'2'}])
        self.assertEqual(len(mail.outbox),1)
        self.assertIn('1.5 years',mail.outbox[0].body)
        self.assertIn('12',mail.outbox[0].body)

    def test_each_of_two_child_seats_requires_its_own_details(self):
        data=self.seat_offer()
        self.quote.extra_requests={'CHILD_SEAT':2}
        self.quote.save()
        self.option.total_price_gross=360
        self.option.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        self.assertEqual(self.client.post(self.public_url,data).context['status'],'invalid')
        self.assertEqual(len(mail.outbox),0)
        data.update(child_seat_2_type_number='Booster')
        self.assertEqual(self.client.post(self.public_url,data).status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,360)
        self.assertEqual(len(booking.child_seat_details),2)
        self.assertEqual(booking.child_seat_details[1]['age'],'')
        self.assertEqual(booking.child_seat_details[1]['type_number'],'Booster')

    def check_seat_with_one_detail(self, field, value):
        data=self.seat_offer()
        data={key:value for key,value in data.items() if not key.startswith('child_seat_')}
        data['child_seat_1_'+field]=value
        response=self.client.post(self.public_url,data)
        self.assertEqual(response.status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_price_gross,330)
        self.assertEqual(booking.extras.get().quantity,1)
        self.assertEqual(len(mail.outbox),1)
        self.assertNotIn('None',str(booking.child_seat_details))
        return booking

    def test_seat_age_only_sends_years_to_supplier(self):
        booking=self.check_seat_with_one_detail('age_years','0.5')
        self.assertEqual(booking.child_seat_details[0]['age'],'0.5 years')
        self.assertIn('0.5 years',mail.outbox[0].body)

    def test_seat_weight_only_can_be_booked(self):
        booking=self.check_seat_with_one_detail('weight','12')
        self.assertEqual(booking.child_seat_details[0]['weight'],'12')

    def test_seat_height_only_can_be_booked(self):
        booking=self.check_seat_with_one_detail('height','90')
        self.assertEqual(booking.child_seat_details[0]['height'],'90')

    def test_seat_number_only_can_be_booked(self):
        booking=self.check_seat_with_one_detail('type_number','#5')
        self.assertEqual(booking.child_seat_details[0]['type_number'],'#5')

    def test_old_open_form_preserves_months_instead_of_reinterpreting_them_as_years(self):
        booking=self.check_seat_with_one_detail('age_months','18')
        self.assertEqual(booking.child_seat_details[0]['age'],'18 months')

    def test_child_seat_price_mismatch_explains_review_and_sends_nothing(self):
        data=self.seat_offer()
        self.option.total_price_gross=331
        self.option.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        response=self.client.post(self.public_url,data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertContains(response,self.cfg.wording['English']['blocked_price_review'])
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['driver_1_age'], '')
        self.assertEqual(self.link.draft_data['driver_1_license_months'], '')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_seat_details_are_carried_into_operator_review(self):
        data=self.seat_offer()
        missing = self.client.post(self.public_url, {**self.public_data, 'action':'review'})
        self.assertEqual(missing.context['status'], 'invalid')
        self.assertContains(missing, self.cfg.wording['English']['seat_required'])
        self.link.refresh_from_db()
        self.assertNotEqual(self.link.state, CustomerBookingLink.OWNER_REVIEW)
        self.client.post(self.public_url,{**data,'action':'review'})
        self.client.force_login(self.user)
        response=self.client.get(reverse('quotes:booking_from_offer',args=[self.quote.quote_number,self.option.pk]))
        initial=response.context['form'].initial
        self.assertEqual(initial['child_seat_1_age'],'1.5 years')
        self.assertEqual(initial['child_seat_1_weight'],'12')

    def test_old_review_draft_keeps_its_recorded_months(self):
        self.seat_offer()
        self.link.draft_data={'child_seat_1_age_months':'18'}
        self.link.save(update_fields=['draft_data'])
        self.client.force_login(self.user)
        response=self.client.get(reverse('quotes:booking_from_offer',args=[self.quote.quote_number,self.option.pk]))
        self.assertEqual(response.context['form'].initial['child_seat_1_age'],'18 months')

    def test_seat_choice_wording_migration_preserves_custom_text_and_enabled_settings(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0048_customer_booking_seat_choices')
        self.cfg.wording['English']['seats_hint']=migration.OLD_HINTS['English']
        self.cfg.wording['Hebrew']['seat_age_years']='TEST CUSTOM YEARS'
        self.cfg.save()
        migration.update_wording(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['English']['seats_hint'],migration.ADDITIONS['English']['seats_hint'])
        self.assertEqual(self.cfg.wording['Hebrew']['seat_age_years'],'TEST CUSTOM YEARS')
        self.assertTrue(self.cfg.enabled)
        self.assertEqual(self.cfg.owner_email,'owner@example.com')

    def test_child_seat_wording_migration_preserves_custom_text_and_enabled_settings(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0042_customer_booking_child_seats')
        self.cfg.wording['English']['button']='CUSTOM ACTION'
        self.cfg.wording['English']['seat_type']='CUSTOM SEAT LABEL'
        self.cfg.wording['Hebrew']['button']=migration.PATCHES['Hebrew']['button']['before']
        self.cfg.save()
        migration.update_wording(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['English']['button'],'CUSTOM ACTION')
        self.assertEqual(self.cfg.wording['English']['seat_type'],'CUSTOM SEAT LABEL')
        self.assertEqual(self.cfg.wording['Hebrew']['button'],migration.PATCHES['Hebrew']['button']['after'])
        self.assertTrue(self.cfg.enabled)
        self.assertEqual(self.cfg.owner_email,'owner@example.com')

    def setUp(self):
        test_quote_conversion.QuoteConversionTests.setUp(self)
        self.quote.pickup_datetime=timezone.now()+timedelta(days=30)
        self.quote.return_datetime=self.quote.pickup_datetime+timedelta(days=3)
        self.quote.pickup_datetime=self.quote.pickup_datetime.replace(hour=10,minute=0,second=0,microsecond=0)
        self.quote.return_datetime=self.quote.pickup_datetime+timedelta(days=3)
        self.quote.language='English'
        self.quote.driver_count=2
        self.quote.created_by_user=self.user
        self.quote.valid_until=timezone.now()+timedelta(days=7)
        self.quote.save()
        self.option.total_price_gross=300
        self.option.deposit_amount=300
        self.option.supplier_name_snapshot='TEST RENTAL'
        self.option.vehicle_group_name_snapshot='TEST GROUP'
        self.option.vehicle_models_snapshot='TEST MODEL'
        self.option.save()
        self.supplier.booking_email='supplier@example.com'
        self.supplier.minimum_driver_age=18
        self.supplier.minimum_license_months=0
        self.supplier.customer_conditions={'driver_rules': {'version':1,'surcharge_age_below':24,'surcharge_license_months_below':12}}
        self.supplier.save()
        self.cfg=CustomerBookingSettings.objects.first() or CustomerBookingSettings()
        self.cfg.enabled=True
        self.cfg.owner_email='owner@example.com'
        self.cfg.public_base_url='https://booking.example.com'
        self.cfg.wording=json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))
        self.cfg.submission_email_copy={}
        self.cfg.save()
        prepare_offer(self.quote,[self.option],presentation={})
        self.link=CustomerBookingLink.objects.get(quote=self.quote)
        self.public_url=reverse('quotes:customer_booking',args=[secret(self.link),self.option.pk])
        self.client.logout()
        self.public_data=dict(phone='+48123456789',address='100 TEST STREET',postcode='10000',
            driver_1_name='TEST FIRST',driver_1_age=30,driver_1_license_months=120,
            driver_2_name='TEST SECOND',driver_2_age=35,driver_2_license_months=180,consent='on')

    def test_get_is_private_and_never_creates_booking_or_email(self):
        response=self.client.get(self.public_url)
        self.assertEqual(response.status_code,200)
        self.assertIn('no-store',response['Cache-Control'])
        self.assertEqual(response['Referrer-Policy'],'same-origin')
        self.assertIn('noindex',response['X-Robots-Tag'])
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_normal_driver_needs_no_age_or_licence_months_and_one_action(self):
        response=self.client.get(self.public_url)
        self.assertContains(response,'type="submit"',count=2)
        data={k:v for k,v in self.public_data.items() if not k.endswith(('_age','_license_months'))}
        self.assertEqual(self.client.post(self.public_url,data).status_code,302)
        self.assertEqual(len(mail.outbox),1)

    def test_summary_shows_service_and_address_has_no_separate_postcode(self):
        response=self.client.get(self.public_url)
        self.assertContains(response,self.cfg.wording['English']['locations'][self.quote.pickup_service])
        self.assertContains(response,self.cfg.wording['English']['locations'][self.quote.return_service])
        self.assertNotContains(response,'name="postcode"')
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(Booking.objects.get().customer_address_snapshot,'100 TEST STREET')

    def test_customer_can_book_with_a_local_phone_and_without_a_home_address(self):
        response = self.client.get(self.public_url)
        self.assertContains(response, self.cfg.wording['English']['home_address_hint'])
        self.assertContains(response, 'type="tel"')
        self.assertFalse(response.context['form'].fields['address'].required)
        data = {field: value for field, value in self.public_data.items() if field != 'address'}
        data['phone'] = '050-000-1234'

        self.assertEqual(self.client.post(self.public_url, data).status_code, 302)
        booking = Booking.objects.get(source_quote=self.quote)
        self.assertEqual(booking.customer_phone_1_snapshot, '0500001234')
        self.assertEqual(booking.customer_address_snapshot, '')
        self.assertEqual(len(mail.outbox), 1)

    def test_customer_can_add_second_driver_without_changing_saved_price(self):
        self.quote.driver_count=1
        self.quote.save()
        self.link.baseline=baseline(self.quote)
        self.link.save()
        response=self.client.post(self.public_url,{**self.public_data,'driver_count':'2'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(Booking.objects.get().drivers.count(),2)
        self.assertEqual(Booking.objects.get().total_price_gross,300)

    def test_third_driver_needs_a_name_and_cannot_bypass_price_validation(self):
        form=DetailsForm({**self.public_data,'driver_count':'3'},quote=self.quote,labels=self.cfg.wording['English'])
        self.assertFalse(form.is_valid())
        self.assertIn('driver_3_name',form.errors)
        response=self.client.post(self.public_url,{**self.public_data,'driver_count':'3','driver_3_name':'TEST THIRD'})
        self.assertEqual(response.context['status'],'blocked')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_email_link_requires_complete_details_before_review(self):
        self.cfg.email_owner_on_review = True
        self.cfg.save()
        for field, value in [('phone',''), ('driver_1_name','ישראל ישראלי'),
                             ('driver_2_name','Иван Иванов'), ('driver_2_name','Test'),
                             ('driver_2_name','Test -'), ('driver_2_name',''), ('consent','')]:
            with self.subTest(field=field, value=value):
                response = self.client.post(self.public_url, {**self.public_data, 'driver_count':2,
                                                            'action':'review', field:value})
                self.assertIn(field, response.context['form'].errors)
                self.assertNotContains(response, 'formnovalidate')
                self.link.refresh_from_db()
                self.assertNotEqual(self.link.state, CustomerBookingLink.OWNER_REVIEW)
                self.assertFalse(mail.outbox)
                self.assertFalse(Booking.objects.exists())

    def test_review_stores_only_checked_names_and_normalizes_punctuation(self):
        response = self.client.post(self.public_url, {**self.public_data, 'action':'review',
            'driver_count':1, 'driver_1_name':"  Anne-Marie   O’Neil ", 'driver_2_name':'Ignored Name'})
        self.assertEqual(response.status_code, 302)
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['driver_1_name'], "Anne-Marie O'Neil")
        self.assertNotIn('driver_2_name', self.link.draft_data)

    def test_owner_review_sends_only_owner_once_and_blocks_parallel_direct_order(self):
        self.cfg.email_owner_on_review = True
        self.cfg.save(update_fields=['email_owner_on_review'])
        data={**self.public_data,'action':'review','review_message':'TEST REVIEW MESSAGE','driver_count':'3','driver_3_name':'TEST THIRD'}
        self.assertEqual(self.client.post(self.public_url,data).status_code,302)
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,['owner@example.com'])
        self.assertIn(reverse('quotes:customer_review', args=[self.link.pk]), mail.outbox[0].body)
        self.assertNotIn('TEST REVIEW MESSAGE', mail.outbox[0].body)
        self.assertNotIn('supplier@example.com',mail.outbox[0].to)
        self.assertFalse(Booking.objects.exists())
        self.client.post(self.public_url,data)
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(len(mail.outbox),1)
        self.assertFalse(Booking.objects.exists())
        self.client.force_login(self.user)
        response=self.client.get(reverse('quotes:booking_from_offer',args=[self.quote.quote_number,self.option.pk]))
        self.assertEqual(str(response.context['form'].initial['driver_count']),'3')
        self.assertContains(response,'TEST REVIEW MESSAGE')

    def test_owner_review_failure_is_not_retried_and_preserves_customer_message(self):
        from smtplib import SMTPException
        self.cfg.email_owner_on_review = True
        self.cfg.save(update_fields=['email_owner_on_review'])
        with patch('quotes.customer_booking.EmailMultiAlternatives.send',side_effect=SMTPException('test')):
            self.client.post(self.public_url,{**self.public_data,'action':'review','review_message':'TEST RETAIN'})
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['_review_delivery'],'FAILED')
        self.assertEqual(self.link.draft_data['review_message'],'TEST RETAIN')
        response = self.client.get(self.public_url)
        self.assertContains(response, self.cfg.wording['English']['owner_review_received'])
        self.client.post(self.public_url,{'action':'review'})
        self.assertEqual(len(mail.outbox),0)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('quotes:attention_queue')), reverse('quotes:customer_review', args=[self.link.pk]))

    @override_settings(WORK_MAIL_MODE='preview')
    def test_owner_review_respects_non_live_mail_mode(self):
        self.cfg.email_owner_on_review = True
        self.cfg.save(update_fields=['email_owner_on_review'])
        self.client.post(self.public_url,{**self.public_data,'action':'review','review_message':'TEST REVIEW'})
        self.assertEqual(len(mail.outbox),0)
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['_review_delivery'],'FAILED')

    def test_owner_review_keeps_third_driver_after_direct_price_check_blocks(self):
        self.client.post(self.public_url,{**self.public_data,'driver_count':'3','driver_3_name':'TEST THIRD'})
        self.client.post(self.public_url,{**self.public_data,'driver_count':'3','driver_3_name':'TEST THIRD',
                                         'action':'review','review_message':'PLEASE CHECK'})
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['driver_count'],'3')
        self.assertEqual(self.link.draft_data['driver_3_name'],'TEST THIRD')
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Booking.objects.exists())

    def open_operator_review(self, **changes):
        data = {**self.public_data, 'review_message': 'CHECK WITH IDAN', **changes}
        response = self.client.post(self.public_url, {**data, 'action': 'review'})
        self.assertEqual(response.status_code, 302)
        self.client.force_login(self.user)
        url = reverse('quotes:customer_review', args=[self.link.pk])
        return url, data, self.client.get(url)

    def configure_submission_email(self):
        copy = load_submission_copy()
        copy['reply_text'] = 'TEST OWNER REPLY INVITATION'
        self.cfg.submission_email_copy = copy
        self.cfg.save(update_fields=['submission_email_copy'])
        return copy

    def test_direct_submission_sends_one_customer_receipt_after_supplier(self):
        copy = self.configure_submission_email()
        SupplierLocation.objects.create(supplier=self.supplier, location_code='TEST-CENTER',
            location_name='TEST CITY BRANCH', city=self.quote.pickup_city)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.public_url, self.public_data)
            self.assertEqual(response.status_code, 302)
            self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com']])

        booking = Booking.objects.get(source_quote=self.quote)
        receipt = mail.outbox[1]
        self.link.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(booking.submission_email_status, Booking.SubmissionEmailStatus.SENT)
        self.assertEqual(receipt.to, [self.customer.email])
        self.assertEqual(receipt.reply_to, ['owner@example.com'])
        html = receipt.alternatives[0].content
        self.assertIn('dir="rtl"', html)
        for body in (receipt.body, html):
            self.assertIn(booking.booking_number, body)
            self.assertIn(copy['status'], body)
            self.assertIn(copy['payment']['heading'], body)
            self.assertIn(copy['video']['url'], body)
            self.assertIn('TEST OWNER REPLY INVITATION', body)
            self.assertLess(body.index(copy['read_documents']), body.index(copy['reply_heading']))
            self.assertLess(body.index(copy['reply_heading']), body.index(copy['payment']['heading']))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.public_url, self.public_data)
        send_submission_receipt(booking, booking.supplier_deliveries.get(), self.cfg)
        self.assertEqual(len(mail.outbox), 2)

    def test_review_only_sends_customer_receipt_after_operator_sends_to_supplier(self):
        copy = self.configure_submission_email()
        SupplierLocation.objects.create(supplier=self.supplier, location_code='TEST-PREPAY',
            location_name='TEST PREPAID BRANCH', city=self.quote.pickup_city, requires_prepayment=True)
        url, data, page = self.open_operator_review()
        self.assertEqual(len(mail.outbox), 0)
        submitted = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, submitted)
        self.assertEqual(response.status_code, 302)
        self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com'], [self.customer.email]])
        self.assertNotIn(copy['payment']['heading'], mail.outbox[1].body)
        self.assertNotIn(copy['payment']['heading'], mail.outbox[1].alternatives[0].content)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, submitted)
        self.assertEqual(len(mail.outbox), 2)

    def test_failed_customer_receipt_preserves_supplier_success_without_retry(self):
        self.configure_submission_email()
        with patch('bookings.customer_submission_email.submission_email') as make_receipt:
            make_receipt.return_value.send.side_effect = SMTPException('TEST')
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(self.public_url, self.public_data)
            booking = Booking.objects.get(source_quote=self.quote)
            delivery = booking.supplier_deliveries.get()
            send_submission_receipt(booking, delivery, self.cfg)
        make_receipt.return_value.send.assert_called_once()
        self.link.refresh_from_db()
        self.assertEqual(booking.submission_email_status, Booking.SubmissionEmailStatus.FAILED)
        self.assertEqual(self.link.state, 'SENT')
        self.assertEqual(booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(delivery.status, 'SENT')
        self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com']])

    def test_receipt_skips_already_confirmed_orders(self):
        self.client.post(self.public_url, self.public_data)
        self.configure_submission_email()
        booking = Booking.objects.get(source_quote=self.quote)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.CONFIRMED)
        send_submission_receipt(booking, booking.supplier_deliveries.get(), self.cfg)
        booking.refresh_from_db()
        self.assertEqual(booking.submission_email_status, '')
        self.assertEqual(len(mail.outbox), 1)

    def test_staff_supplier_send_after_a_failed_review_delivery_notifies_the_customer(self):
        self.configure_submission_email()
        url, data, page = self.open_operator_review()
        submit = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        with patch('quotes.customer_booking.EmailMultiAlternatives.send', side_effect=SMTPException('TEST')):
            self.client.post(url, submit)

        booking = Booking.objects.get(source_quote=self.quote)
        supplier_url = reverse('quotes:supplier_message', args=[booking.pk])
        draft = self.client.get(supplier_url).context
        fields = {key: draft[key] for key in ('recipient', 'subject', 'body', 'send_token')}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(supplier_url, {**fields, 'action': 'send', 'confirm_resend': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com'], [self.customer.email]])
        self.link.refresh_from_db()
        self.assertEqual(self.link.state, 'SENT')
        booking.refresh_from_db()
        self.assertEqual(booking.submission_email_status, Booking.SubmissionEmailStatus.SENT)

    def test_saved_request_appears_in_attention_and_sends_preview_once(self):
        url, data, page = self.open_operator_review()
        queue = self.client.get(reverse('quotes:attention_queue'))
        self.assertContains(queue, url)
        self.assertEqual(queue.context['booking_attention_count'], 1)
        self.assertContains(page, 'CHECK WITH IDAN')
        self.assertContains(page, 'Подтвердить и отправить')
        self.assertContains(page, 'TEST SECOND')
        self.assertIn('no-store', page['Cache-Control'])
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Booking.objects.exists())
        submitted = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        response = self.client.post(url, submitted)
        self.assertEqual(response.status_code, 302, response.content[:500])
        booking = Booking.objects.get(source_quote=self.quote)
        self.assertEqual(booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(booking.drivers.count(), 2)
        self.assertEqual(booking.total_price_gross, Decimal('300.00'))
        self.assertEqual(SupplierEmailDelivery.objects.get(booking=booking).created_by, self.user)
        self.assertEqual(mail.outbox[0].to, ['supplier@example.com'])
        self.assertEqual(mail.outbox[0].cc, [])
        self.assertEqual(mail.outbox[0].body, page.context['letter']['body'])
        self.assertNotIn('CHECK WITH IDAN', mail.outbox[0].body)
        self.assertRedirects(self.client.post(url, submitted), response.url, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(url, {'action': 'dismiss'}), response.url, fetch_redirect_response=False)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotContains(self.client.get(reverse('quotes:attention_queue')), url)
        self.assertEqual(self.client.get(self.public_url).context['status'], 'sent')

    def legacy_review_without_phone(self):
        url, data, _ = self.open_operator_review()
        self.link.refresh_from_db()
        self.link.draft_data['phone'] = ''
        self.link.save(update_fields=['draft_data'])
        return url, data, self.client.get(url)

    def test_missing_fields_can_be_corrected_in_review_before_sending(self):
        url, data, page = self.legacy_review_without_phone()
        self.assertIn('phone', page.context['form'].errors)
        self.assertNotContains(page, 'name="send_token"')
        corrected = {**data, 'phone': self.public_data['phone']}
        response = self.client.post(url, {**corrected, 'action': 'preview'})
        self.assertContains(response, 'Подтвердить и отправить')
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Booking.objects.exists())
        response = self.client.post(url, {**corrected, 'action': 'send', 'send_token': response.context['send_token']})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)

    def test_saved_request_with_a_trailing_plus_and_polish_address_can_be_approved(self):
        phone = '972-50-0001234+'
        address = 'ul. Testowa 4, Łódź'
        url, data, page = self.open_operator_review(phone=phone, address=address)
        self.assertTrue(page.context['form'].is_valid(), page.context['form'].errors)
        self.assertContains(page, 'Подтвердить и отправить')
        self.assertEqual(len(mail.outbox), 0)

        response = self.client.post(url, {**data, 'action': 'send', 'send_token': page.context['send_token']})
        self.assertEqual(response.status_code, 302)
        booking = Booking.objects.get(source_quote=self.quote)
        self.assertEqual(booking.customer_phone_1_snapshot, '+972500001234')
        self.assertEqual(booking.customer_address_snapshot, address)
        self.assertIn('+972500001234', mail.outbox[0].body)
        self.assertEqual(len(mail.outbox), 1)

    def test_expired_review_can_be_removed_and_restored_without_changing_offer(self):
        self.link.expires_at = timezone.now() - timedelta(hours=1)
        self.link.save(update_fields=['expires_at'])
        quote_status = self.quote.status
        url, data, page = self.open_operator_review()
        self.assertContains(page, 'Срок оферты истёк')
        self.assertContains(page, 'Убрать из очереди')
        self.assertNotContains(page, 'name="send_token"')
        queue_url = reverse('quotes:attention_queue')
        for _attempt in range(2):
            self.assertRedirects(self.client.post(url, {'action': 'dismiss'}), queue_url)
        self.link.refresh_from_db()
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, quote_status)
        self.assertEqual(self.link.state, CustomerBookingLink.DISMISSED)
        self.assertEqual(self.link.draft_data['driver_1_name'], data['driver_1_name'])
        response = self.client.get(queue_url)
        self.assertNotContains(response, url)
        self.assertEqual(response.context['booking_attention_count'], 0)
        self.assertContains(self.client.get(queue_url, {'requests': 'removed'}), url)
        self.assertContains(self.client.get(url), 'Вернуть в очередь')
        public = self.client.post(self.public_url, {**data, 'action': 'review'})
        self.assertContains(public, self.cfg.wording['English']['owner_review_dismissed'])
        self.assertRedirects(self.client.post(url, {'action': 'restore'}), queue_url)
        self.assertContains(self.client.get(queue_url), url)
        self.assertContains(self.client.get(url), 'Срок оферты истёк')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_removing_an_incomplete_request_needs_no_form_fields(self):
        url, _data, page = self.legacy_review_without_phone()
        self.assertIn('phone', page.context['form'].errors)
        self.assertContains(page, 'Убрать из очереди')
        self.assertRedirects(self.client.post(url, {'action': 'dismiss'}), reverse('quotes:attention_queue'))
        self.link.refresh_from_db()
        self.assertEqual(self.link.state, CustomerBookingLink.DISMISSED)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_removed_request_blocks_public_and_stale_staff_sends(self):
        url, data, page = self.open_operator_review()
        signed = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        self.client.post(url, {'action': 'dismiss'})
        self.assertRedirects(self.client.post(url, signed), url)
        self.assertRedirects(self.client.get(self.url), url)
        self.assertContains(self.client.post(self.public_url, data), self.cfg.wording['English']['owner_review_dismissed'])
        self.client.post(url, {'action': 'restore'})
        self.assertContains(self.client.post(url, signed), 'Проверьте новый предпросмотр')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_removing_latest_request_does_not_revive_an_older_request(self):
        url, _data, _page = self.open_operator_review()
        self.link.refresh_from_db()
        older = CustomerBookingLink.objects.create(
            quote=self.quote, token_digest='older-test-link', baseline=self.link.baseline,
            expires_at=self.link.expires_at, revoked=True, state=CustomerBookingLink.OWNER_REVIEW,
            draft_data=self.link.draft_data,
        )
        CustomerBookingLink.objects.filter(pk=older.pk).update(created_at=self.link.created_at - timedelta(days=1))
        self.client.post(url, {'action': 'dismiss'})
        response = self.client.get(reverse('quotes:attention_queue'))
        self.assertEqual(response.context['booking_attention_count'], 0)
        self.assertNotContains(response, reverse('quotes:customer_review', args=[older.pk]))

    def test_review_with_unavailable_option_keeps_details_and_blocks_send(self):
        url, data, page = self.open_operator_review()
        token = page.context['send_token']
        self.link.refresh_from_db()
        original = self.link.draft_data.copy()
        self.option.is_included = False
        self.option.save(update_fields=['is_included'])
        for key in (self.option.pk, None, 'invalid', [self.option.pk]):
            with self.subTest(option_id=key):
                self.link.draft_data = {**original, '_option_id': key}
                self.link.save(update_fields=['draft_data'])
                self.assertContains(self.client.get(reverse('quotes:attention_queue')), url)
                for response in (self.client.get(url), self.client.post(url, {
                        **data, 'action': 'send', 'send_token': token})):
                    self.assertContains(response, 'Выбранный вариант больше недоступен')
                    self.assertContains(response, data['driver_1_name'])
                    self.assertContains(response, reverse('quotes:inquiry_saved', args=[self.quote.quote_number]))
                    self.assertNotContains(response, 'name="send_token"')
                    self.assertNotContains(response, 'value="preview"')
                self.assertFalse(Booking.objects.exists())
                self.assertFalse(mail.outbox)

    def test_changed_price_disables_approval_even_with_a_saved_preview(self):
        url, data, page = self.open_operator_review()
        self.assertTrue(page.context['send_token'])
        self.rate.daily_rate_gross = 120
        self.rate.save(update_fields=['daily_rate_gross'])
        response = self.client.post(url, {**data, 'action': 'send', 'send_token': page.context['send_token']})
        self.assertContains(response, 'Цена или депозит изменились')
        self.assertNotContains(response, 'name="send_token"')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_changed_details_require_a_fresh_preview_and_can_then_send(self):
        url, data, page = self.open_operator_review()
        changed = {**data, 'address': 'CORRECTED ADDRESS', 'action': 'send', 'send_token': page.context['send_token']}
        response = self.client.post(url, changed)
        self.assertContains(response, 'Проверьте новый предпросмотр')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.post(url, {**changed, 'send_token': response.context['send_token']}).status_code, 302)
        self.assertEqual(Booking.objects.get().customer_address_snapshot, 'CORRECTED ADDRESS')

    def test_staff_review_flags_address_script_and_accepts_polish_letters(self):
        self.quote.return_service = 'ADDRESS'
        for address, is_valid in [('TEST ADDRESS קרקוב', False), ('TEST STREET Łódź', True)]:
            form = DetailsForm({**self.public_data, 'return_address': address}, quote=self.quote,
                               labels=self.cfg.wording['English'], operator_review=True)
            self.assertEqual(form.is_valid(), is_valid, form.errors)
            if not is_valid:
                self.assertIn('return_address', form.errors)

    def test_review_requires_authorized_operator_and_csrf(self):
        from django.contrib.auth import get_user_model
        url, data, page = self.open_operator_review()
        payload = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(url, payload).status_code, 403)
        self.assertEqual(client.post(url, {'action': 'dismiss'}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user(username='other-operator'))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, payload).status_code, 404)
        self.assertEqual(self.client.post(url, {'action': 'dismiss'}).status_code, 404)
        self.assertNotContains(self.client.get(reverse('quotes:attention_queue')), url)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_failed_supplier_delivery_stays_visible_and_repeats_keep_one_booking(self):
        self.configure_submission_email()
        url, data, page = self.open_operator_review()
        payload = {**data, 'action': 'send', 'send_token': page.context['send_token']}
        with patch('quotes.customer_booking.EmailMultiAlternatives.send', side_effect=SMTPException('test')) as send:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(self.client.post(url, payload), response.url, fetch_redirect_response=False)
        send.assert_called_once()
        booking = Booking.objects.get()
        self.assertEqual(booking.status, Booking.Status.DRAFT)
        self.assertEqual(SupplierEmailDelivery.objects.get().status, 'FAILED')
        self.assertEqual(booking.submission_email_status, '')
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(self.client.get(reverse('quotes:attention_queue')), 'Проверьте отправку письма поставщику')

    def test_new_booking_guide_uses_editable_short_sections_in_html_and_text(self):
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        for key in ('intro_title','intro_online_title','intro_online_text','intro_review_title','intro_review_text','intro_support','intro_confirmation'):
            self.cfg.wording['English'][key]='TEST '+key
        self.cfg.save()
        context=_quote_preview_context(self.quote,is_email=True)
        html=render_to_string('quotes/quote_preview.html',context)
        plain=render_to_string('quotes/quote_email.txt',context)
        self.assertIn('class="customer-booking-guide"',html)
        for key in ('intro_online_title','intro_online_text','intro_review_title','intro_review_text','intro_support','intro_confirmation'):
            self.assertIn('TEST '+key,html)
            self.assertIn('TEST '+key,plain)

    def test_review_wording_migration_preserves_custom_labels_and_configuration(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0041_customer_booking_review_choices')
        self.cfg.wording['English']['intro']='CUSTOM INTRO'
        self.cfg.wording['Hebrew']['intro']=migration.PATCHES['Hebrew']['intro']['before']
        self.cfg.save()
        migration.update_wording(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['English']['intro'],'CUSTOM INTRO')
        self.assertEqual(self.cfg.wording['Hebrew']['intro'],migration.PATCHES['Hebrew']['intro']['after'])
        self.assertTrue(self.cfg.enabled)
        self.assertEqual(self.cfg.owner_email,'owner@example.com')

    def test_marked_driver_requires_age_and_licence_months(self):
        data={k:v for k,v in self.public_data.items() if not k.endswith(('_age','_license_months'))}
        form=DetailsForm({**data,'driver_1_young':'on'},quote=self.quote,labels=self.cfg.wording['English'])
        self.assertFalse(form.is_valid())
        self.assertIn('driver_1_age',form.errors)
        self.assertIn('driver_1_license_months',form.errors)

    def test_existing_exception_cannot_be_removed_from_customer_submission(self):
        self.quote.driver_requirements={'exception':True,'drivers':[{'age':22,'license_months':30}]}
        form=DetailsForm(self.public_data,quote=self.quote,labels=self.cfg.wording['English'])
        self.assertFalse(form.is_valid())
        self.assertIn('__all__',form.errors)

    def test_stricter_supplier_limits_require_manual_review_without_sending(self):
        self.supplier.minimum_driver_age=25
        self.supplier.save()
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_https_csrf_rejection_preserves_form_and_safe_retry_sends_once(self):
        client=Client(enforce_csrf_checks=True)
        page=client.get(self.public_url,secure=True)
        token=page.context['csrf_token']
        data={**self.public_data,'csrfmiddlewaretoken':str(token)}
        rejected=client.post(self.public_url,data,secure=True,HTTP_ORIGIN='null')
        self.assertEqual(rejected.status_code,403)
        self.assertContains(rejected,self.cfg.wording['English']['csrf_error'],status_code=403)
        self.assertContains(rejected,'TEST FIRST',status_code=403)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)
        data['csrfmiddlewaretoken']=str(rejected.context['csrf_token'])
        accepted=client.post(self.public_url,data,secure=True,HTTP_ORIGIN='https://testserver')
        self.assertEqual(accepted.status_code,302)
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),1)

    def test_invalid_missing_fields_do_not_progress_or_send(self):
        response=self.client.post(self.public_url,{'driver_1_name':'BAD'})
        self.assertEqual(response.context['status'],'invalid')
        self.assertContains(response,self.cfg.wording['English']['owner_review_button'])
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_public_validation_uses_existing_calculation(self):
        form=DetailsForm({**self.public_data,'agreed_total_gross':'1'},quote=self.quote,labels=self.cfg.wording['English'])
        self.assertTrue(form.is_valid(),form.errors)
        data,result=validated_calculation(self.option,form.cleaned_data)
        self.assertNotIn('agreed_total_gross', data)
        self.assertEqual(result['total'],300)
        self.assertEqual(data['driver_1_name'],'TEST FIRST')

    def test_correct_request_sends_supplier_and_cc_owner_once(self):
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.status,'WAITING_CONFIRMATION')
        self.assertEqual(booking.total_price_gross,300)
        self.assertEqual(booking.drivers.count(),2)
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,['supplier@example.com'])
        self.assertEqual(mail.outbox[0].cc,['owner@example.com'])
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),1)

    def test_one_offer_cannot_send_orders_to_two_different_suppliers(self):
        from suppliers.models import Supplier, VehicleGroup
        from .models import QuoteOption
        other = Supplier.objects.create(supplier_code='TEST-OTHER', supplier_name='TEST OTHER RENTAL',
                                        booking_email='other-supplier@example.com')
        group = VehicleGroup.objects.create(supplier=other, group_code='OTHER', group_name='TEST OTHER GROUP')
        option = QuoteOption.objects.create(quote=self.quote, supplier=other, vehicle_group=group,
            comparison_class=self.option.comparison_class, supplier_name_snapshot='TEST OTHER RENTAL',
            vehicle_group_name_snapshot='TEST OTHER GROUP', total_price_gross=300, currency='PLN')
        self.link.baseline=baseline(self.quote)
        self.link.save()
        second_url=reverse('quotes:customer_booking',args=[secret(self.link),option.pk])
        self.assertEqual(self.client.post(self.public_url,self.public_data).status_code,302)
        response=self.client.post(second_url,self.public_data)
        self.assertEqual(response.context['status'],'sent')
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(Booking.objects.get().supplier_id,self.supplier.pk)
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,['supplier@example.com'])

    def test_old_link_changed_price_and_expired_links_cannot_send(self):
        self.option.total_price_gross=301
        self.option.save()
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertEqual(len(mail.outbox),0)
        self.link.expires_at=timezone.now()-timedelta(seconds=1)
        self.link.save()
        self.assertEqual(self.client.post(self.public_url,self.public_data).context['status'],'blocked')

    def test_corrected_offer_gets_new_link_and_old_version_is_revoked(self):
        self.option.total_price_gross=301
        self.option.save()
        prepare_offer(self.quote,[self.option])
        self.link.refresh_from_db()
        self.assertTrue(self.link.revoked)
        self.assertEqual(CustomerBookingLink.objects.filter(quote=self.quote,revoked=False).count(),1)
        self.assertEqual(self.client.get(self.public_url).status_code,404)

    def test_quote_terms_changes_invalidate_link(self):
        from .models import QuoteDocumentBlock
        QuoteDocumentBlock.objects.create(quote=self.quote,block_key='TEST',content='Changed terms')
        self.assertEqual(self.client.post(self.public_url,self.public_data).context['status'],'blocked')
        self.assertFalse(Booking.objects.exists())

    def test_payload_cannot_change_commercial_inputs(self):
        self.client.post(self.public_url,{**self.public_data,'vehicle_group':'999','manual_adjustment_amount':'-300',
            'total_price_gross':'1','pickup_date':'2040-01-01','recipient':'attacker@example.com','owner_email':'attacker@example.com'})
        booking=Booking.objects.get()
        self.assertEqual(booking.vehicle_group_id,self.group.pk)
        self.assertEqual(booking.total_price_gross,300)
        self.assertEqual(booking.pickup_datetime,self.quote.pickup_datetime)
        self.assertEqual(mail.outbox[0].to,['supplier@example.com'])

    def test_unavailable_service_and_unknown_deposit_go_to_email(self):
        self.group.deposit_amount=None
        self.group.save()
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_smtp_uncertainty_never_retries(self):
        with patch('quotes.customer_booking.EmailMultiAlternatives.send',side_effect=OSError('unknown')):
            self.client.post(self.public_url,self.public_data)
        self.link.refresh_from_db()
        self.assertEqual(self.link.state,'REVIEW')
        self.assertEqual(SupplierEmailDelivery.objects.get().status,'FAILED')
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),0)

    def test_revoked_wrong_option_and_unknown_tokens_are_404(self):
        self.assertEqual(self.client.get(self.public_url.replace(secret(self.link),'x'*64)).status_code,404)
        self.assertEqual(self.client.get(reverse('quotes:customer_booking',args=[secret(self.link),999])).status_code,404)
        self.link.revoked=True
        self.link.save()
        self.assertEqual(self.client.get(self.public_url).status_code,404)

    def test_server_key_rotation_invalidates_old_links_and_prepares_new_one(self):
        with override_settings(SECRET_KEY='INVENTED-ROTATED-TEST-KEY'):
            self.assertEqual(self.client.get(self.public_url).status_code,404)
            prepare_offer(self.quote,[self.option])
            self.link.refresh_from_db()
            self.assertTrue(self.link.revoked)
            current=CustomerBookingLink.objects.get(quote=self.quote,revoked=False)
            self.assertEqual(self.client.get(reverse('quotes:customer_booking',args=[secret(current),self.option.pk])).status_code,200)

    def test_csrf_required(self):
        response=Client(enforce_csrf_checks=True).post(self.public_url,self.public_data)
        self.assertEqual(response.status_code,403)

    def test_explicit_manual_save_keeps_data_without_sending_or_booking(self):
        self.client.post(self.public_url,{**self.public_data,'action':'manual','consent':''})
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['driver_1_name'],'TEST FIRST')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)
        self.client.force_login(self.user)
        response=self.client.get(self.url)
        self.assertEqual(response.context['form'].initial['driver_1_name'],'TEST FIRST')

    def test_manual_order_first_blocks_public_duplicate(self):
        from bookings.quote_conversion import create_draft, review_snapshot
        form=DetailsForm(self.public_data,quote=self.quote,labels=self.cfg.wording['English'])
        self.assertTrue(form.is_valid())
        data,result=validated_calculation(self.option,form.cleaned_data)
        create_draft(self.option,data,result,review_snapshot(self.option,data,result),self.user)
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'pending')
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),0)

    def test_known_commercial_issues_route_to_manual_without_send(self):
        for field,value in [('cross_border_requested',True)]:
            original=getattr(self.quote,field)
            setattr(self.quote,field,value)
            self.quote.save()
            self.assertEqual(self.client.post(self.public_url,self.public_data).context['status'],'blocked')
            setattr(self.quote,field,original)
            self.quote.save()
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_ordinary_notes_do_not_block_or_leak_internal_request_text(self):
        self.quote.customer_notes='TEST ORDINARY REQUEST NOTE'
        self.quote.save()
        self.option.customer_comment='TEST CUSTOMER VISIBLE NOTE'
        self.option.save()
        response=self.client.get(self.public_url)
        self.assertEqual(response.context['status'],'')
        self.assertContains(response,'TEST CUSTOMER VISIBLE NOTE')
        self.assertNotContains(response,'TEST ORDINARY REQUEST NOTE')
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(Booking.objects.count(),1)
        self.assertEqual(len(mail.outbox),1)
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.customer_notes,'TEST ORDINARY REQUEST NOTE')

    def test_explicit_manual_requirement_still_blocks(self):
        self.option.calculation_snapshot={'requires_manual_booking':True}
        self.option.save()
        # A newly issued version can explicitly require manual handling.
        self.link.baseline=baseline(self.quote)
        self.link.save()
        response=self.client.post(self.public_url,self.public_data)
        self.assertEqual(response.context['status'],'blocked')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_manual_link_opens_page_without_requiring_mail_app(self):
        response=self.client.get(self.public_url)
        url=response.context['manual']
        self.assertTrue(url.startswith(self.public_url+'?mode=email'))
        page=self.client.get(url)
        self.assertContains(page,'owner@example.com')
        self.assertContains(page,self.quote.quote_number)
        self.assertContains(page,self.cfg.wording['English']['manual_instructions'])
        self.assertNotContains(page,'id="customer-details"')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_hotel_placeholder_must_be_replaced_with_real_address(self):
        self.quote.return_service='ADDRESS'
        self.quote.return_address='Your hotel address'
        self.quote.save()
        form=DetailsForm(quote=self.quote,labels=self.cfg.wording['English'])
        self.assertEqual(form.fields['return_address'].initial,'')
        bound=DetailsForm({**self.public_data,'return_address':'Your hotel address'},
                          quote=self.quote,labels=self.cfg.wording['English'])
        self.assertFalse(bound.is_valid())
        self.assertIn('return_address',bound.errors)

    def test_wording_migration_preserves_custom_text_and_enabled_state(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0038_customer_booking_wording')
        old=migration.PATCHES['Hebrew']['button']['before']
        self.cfg.wording['Hebrew']['button']=old
        self.cfg.wording['English']['button']='CUSTOM BUTTON'
        self.cfg.save()
        migration.update_wording(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['Hebrew']['button'],migration.PATCHES['Hebrew']['button']['after'])
        self.assertEqual(self.cfg.wording['English']['button'],'CUSTOM BUTTON')
        self.assertTrue(self.cfg.enabled)

    def test_owner_cc_and_multiple_supplier_recipients_are_trusted(self):
        self.supplier.booking_email='supplier@example.com;branch@example.com'
        self.supplier.save()
        self.client.post(self.public_url,self.public_data)
        self.assertEqual(mail.outbox[0].to,['supplier@example.com','branch@example.com'])
        self.assertEqual(mail.outbox[0].cc,['owner@example.com'])

    def test_operator_cannot_silently_send_public_order_again(self):
        self.client.post(self.public_url,self.public_data)
        booking=Booking.objects.get()
        self.client.force_login(self.user)
        url=reverse('quotes:supplier_message',args=[booking.pk])
        response=self.client.get(url)
        self.client.post(url,dict(action='send',recipient='supplier@example.com',subject='Changed subject',
            body=response.context['body'],send_token=response.context['send_token']))
        self.assertEqual(len(mail.outbox),1)

    def test_configuration_never_enables_work_mail_test_mode(self):
        from django.core.management import call_command, CommandError
        with override_settings(WORK_MAIL_MODE='test-only'):
            with self.assertRaises(CommandError):
                call_command('configure_customer_booking',base_url='https://booking.example.com',
                             owner_email='owner@example.com',enable=True)

    def test_operator_after_public_redirects_to_same_order(self):
        self.client.post(self.public_url,self.public_data)
        booking=Booking.objects.get()
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(self.url),reverse('quotes:booking_detail',args=[booking.pk]),fetch_redirect_response=False)

    def test_email_has_online_button_and_checklist_with_early_reply_instructions(self):
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        self.link.delete()
        for language in ('English', 'Hebrew'):
            with self.subTest(language=language):
                self.quote.language = language
                self.quote.save(update_fields=['language'])
                context = _quote_preview_context(self.quote, is_email=True)
                html = render_to_string('quotes/quote_preview.html', context)
                plain = render_to_string('quotes/quote_email.txt', context)
                labels = self.cfg.wording[language]
                self.assertIn('/customer-booking/', html)
                self.assertEqual(html.count(labels['intro']), 1)
                self.assertNotIn('BOOKING_PROCESS', {block.block_key for block in context['blocks']})
                details = next(block for block in context['blocks'] if block.block_key == 'ORDER_DETAILS')
                self.assertIn('class="card order-details"', html)
                self.assertIn('background:#ffdf70', html)
                self.assertIn(details.title, html)
                self.assertIn(details.title, plain)
                self.assertLess(html.index('class="booking-reply-note"'), html.index('class="customer-booking-button"'))
                self.assertLess(html.index('class="customer-booking-button"'), html.index('class="card order-details"'))
                for output in (html, plain):
                    self.assertEqual(output.count(labels['intro_review_text']), 1)
                    self.assertLess(output.index(labels['intro_review_text']), output.index(details.title))

    def test_saved_legacy_checklist_reads_the_current_template_and_keeps_link_valid(self):
        from .customer_booking import baseline
        from .models import QuoteTemplate
        from .views import _quote_preview_context
        self.link.delete()
        _quote_preview_context(self.quote, is_email=True)
        template = QuoteTemplate.objects.get(language='English', is_active=True)
        archived_title, archived_content = template.presentation['previous_order_details'][0]
        stored = self.quote.document_blocks.get(block_key='ORDER_DETAILS')
        stored.title, stored.content = archived_title, archived_content
        stored.save(update_fields=['title', 'content'])
        current = template.blocks.get(block_key='ORDER_DETAILS')
        current.title, current.content = 'TEST CHECKLIST TITLE', 'TEST CHECKLIST FROM TEMPLATE'
        current.save(update_fields=['title', 'content'])
        self.quote.customer_booking_links.all().delete()
        link = prepare_offer(self.quote, [self.option])
        self.assertTrue(link)
        saved_link = self.quote.customer_booking_links.get()
        saved_baseline = baseline(self.quote)
        context = _quote_preview_context(self.quote, is_email=True)
        details = next(block for block in context['blocks'] if block.block_key == 'ORDER_DETAILS')
        self.assertEqual((details.title, details.content), (current.title, current.content))
        stored.refresh_from_db()
        self.assertEqual((stored.title, stored.content), (archived_title, archived_content))
        saved_link.refresh_from_db()
        self.assertFalse(saved_link.revoked)
        self.assertEqual(baseline(self.quote), saved_baseline)

    def test_checklist_update_preserves_custom_settings_and_quote_text(self):
        from importlib import import_module
        from django.apps import apps
        from .models import QuoteTemplate
        from .views import _quote_preview_context
        self.link.delete()
        _quote_preview_context(self.quote, is_email=True)
        template = QuoteTemplate.objects.get(language='English', is_active=True).blocks.get(block_key='ORDER_DETAILS')
        template.content = 'TEST CUSTOM CHECKLIST TEMPLATE'
        template.save(update_fields=['content'])
        saved = self.quote.document_blocks.get(block_key='ORDER_DETAILS')
        saved.content = 'TEST CUSTOM CHECKLIST ON OFFER'
        saved.save(update_fields=['content'])
        self.cfg.wording['English']['intro_review_text'] = 'TEST CUSTOM REPLY'
        self.cfg.save(update_fields=['wording'])
        import_module('quotes.migrations.0054_offer_order_details').update_order_details(apps, None)
        context = _quote_preview_context(self.quote, is_email=True)
        details = next(block for block in context['blocks'] if block.block_key == 'ORDER_DETAILS')
        template.refresh_from_db()
        self.assertEqual(template.content, 'TEST CUSTOM CHECKLIST TEMPLATE')
        self.assertEqual(details.content, 'TEST CUSTOM CHECKLIST ON OFFER')
        self.assertEqual(context['customer_booking']['intro_review_text'], 'TEST CUSTOM REPLY')

    def test_prominent_offer_button_uses_editable_label_and_explains_next_step(self):
        import os
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        self.link.delete()
        for language in ('Hebrew','English'):
            self.quote.language=language
            self.quote.save()
            self.cfg.wording[language]['button']='TEST ACTION FROM DATA'
            self.cfg.wording[language]['button_hint']='TEST NEXT STEP FROM DATA'
            self.cfg.save()
            context=_quote_preview_context(self.quote,is_email=True)
            html=render_to_string('quotes/quote_preview.html',context)
            plain=render_to_string('quotes/quote_email.txt',context)
            self.assertIn('TEST ACTION FROM DATA',html)
            self.assertIn('TEST NEXT STEP FROM DATA',html)
            self.assertIn('TEST NEXT STEP FROM DATA',plain)
            self.assertIn('class="customer-booking-button"',html)
            self.assertIn('background:#b54708;color:#ffffff',html)
            self.assertIn('font-size:24px!important',html)
            self.assertIn('class="customer-booking-action"',html)
            self.assertIn("font-family:Tahoma,'Segoe UI',Arial,sans-serif",html)
            self.assertLess(html.index('class="price-row"'),html.index('class="customer-booking-button"'))
            self.assertLess(html.index('class="customer-booking-button"'),html.index('class="list-box included"'))
            self.assertEqual(html.count('class="customer-booking-button"'),len(context['options']))
            if os.environ.get('CUSTOMER_BOOKING_PREVIEW_DIR'):
                path=Path(os.environ['CUSTOMER_BOOKING_PREVIEW_DIR'])
                path.mkdir(parents=True,exist_ok=True)
                # Show the actual configured default label in the visual sample.
                wording=json.loads(Path('quotes/customer_booking_copy.json').read_text(encoding='utf-8'))[language]
                html=html.replace('TEST ACTION FROM DATA',wording['button']).replace('TEST NEXT STEP FROM DATA',wording['button_hint'])
                (path/(language+'-offer.html')).write_text(html,encoding='utf-8')

    def test_button_migration_updates_old_defaults_and_preserves_custom_labels(self):
        import importlib
        from django.apps import apps
        migration=importlib.import_module('quotes.migrations.0039_customer_booking_button')
        self.cfg.wording['Hebrew']['button']='להזמנת אפשרות זו'
        self.cfg.wording['English']['button']='CUSTOM LABEL'
        self.cfg.save()
        migration.update_button(apps,None)
        self.cfg.refresh_from_db()
        self.assertEqual(self.cfg.wording['Hebrew']['button'],migration.BUTTONS['Hebrew']['button'])
        self.assertEqual(self.cfg.wording['English']['button'],'CUSTOM LABEL')
        self.assertTrue(self.cfg.enabled)

    def test_booking_guidance_migration_preserves_custom_text_and_updates_old_defaults(self):
        import importlib
        from django.apps import apps
        old = importlib.import_module('quotes.migrations.0041_customer_booking_review_choices')
        migration = importlib.import_module('quotes.migrations.0045_offer_booking_guidance')
        self.cfg.wording['English'].update(old.ADDITIONS['English'])
        self.cfg.wording['English']['intro'] = old.PATCHES['English']['intro']['after']
        self.cfg.wording['English'].pop('intro_support', None)
        self.cfg.wording['Hebrew']['intro'] = 'TEST CUSTOM INTRO'
        self.cfg.save()
        migration.update_wording(apps, None)
        migration.update_wording(apps, None)
        self.cfg.refresh_from_db()
        for key, value in migration.WORDING['English'].items():
            self.assertEqual(self.cfg.wording['English'][key], value)
        self.assertEqual(self.cfg.wording['Hebrew']['intro'], 'TEST CUSTOM INTRO')
        self.assertTrue(self.cfg.enabled)

    def test_customer_text_is_read_from_editable_configuration_and_render_preview(self):
        import os
        for language in ('English','Hebrew'):
            self.quote.language=language
            self.quote.save()
            self.link.baseline=baseline(self.quote)
            self.link.save()
            self.cfg.wording[language]['title']='TEST DATABASE TITLE'
            self.cfg.save()
            response=self.client.get(self.public_url)
            self.assertContains(response,'TEST DATABASE TITLE')
            if os.environ.get('CUSTOMER_BOOKING_PREVIEW_DIR'):
                path=Path(os.environ['CUSTOMER_BOOKING_PREVIEW_DIR'])
                path.mkdir(parents=True,exist_ok=True)
                (path/(language+'.html')).write_bytes(response.content)
                contact=self.client.get(self.public_url+'?mode=email')
                (path/(language+'-contact.html')).write_bytes(contact.content)
