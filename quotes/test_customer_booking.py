import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, SimpleTestCase, override_settings, Client
from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking, SupplierEmailDelivery
from bookings import test_quote_conversion
from .models import CustomerBookingSettings, CustomerBookingLink
from .customer_booking import prepare_offer, secret, baseline, DetailsForm, validated_calculation


class ProfileValidationTests(SimpleTestCase):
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

    def test_owner_review_sends_only_owner_once_and_blocks_parallel_direct_order(self):
        data={**self.public_data,'action':'review','review_message':'TEST REVIEW MESSAGE','driver_count':'3','driver_3_name':'TEST THIRD'}
        self.assertEqual(self.client.post(self.public_url,data).status_code,302)
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,['owner@example.com'])
        self.assertIn('TEST REVIEW MESSAGE',mail.outbox[0].body)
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
        with patch('quotes.customer_booking.EmailMultiAlternatives.send',side_effect=SMTPException('test')):
            self.client.post(self.public_url,{'action':'review','review_message':'TEST RETAIN'})
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['_review_delivery'],'FAILED')
        self.assertEqual(self.link.draft_data['review_message'],'TEST RETAIN')
        self.assertEqual(self.client.get(self.public_url).context['status'],'owner_review_pending')
        self.client.post(self.public_url,{'action':'review'})
        self.assertEqual(len(mail.outbox),0)

    @override_settings(WORK_MAIL_MODE='preview')
    def test_owner_review_respects_non_live_mail_mode(self):
        self.client.post(self.public_url,{'action':'review','review_message':'TEST REVIEW'})
        self.assertEqual(len(mail.outbox),0)
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['_review_delivery'],'FAILED')

    def test_owner_review_keeps_third_driver_after_direct_price_check_blocks(self):
        self.client.post(self.public_url,{**self.public_data,'driver_count':'3','driver_3_name':'TEST THIRD'})
        self.client.post(self.public_url,{'action':'review','review_message':'PLEASE CHECK'})
        self.link.refresh_from_db()
        self.assertEqual(self.link.draft_data['driver_count'],'3')
        self.assertEqual(self.link.draft_data['driver_3_name'],'TEST THIRD')
        self.assertIn('TEST THIRD',mail.outbox[0].body)
        self.assertFalse(Booking.objects.exists())

    def test_new_booking_guide_uses_editable_short_sections_in_html_and_text(self):
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        for key in ('intro_title','intro_online_title','intro_online_text','intro_review_title','intro_review_text','intro_confirmation'):
            self.cfg.wording['English'][key]='TEST '+key
        self.cfg.save()
        context=_quote_preview_context(self.quote,is_email=True)
        html=render_to_string('quotes/quote_preview.html',context)
        plain=render_to_string('quotes/quote_email.txt',context)
        self.assertIn('class="customer-booking-guide"',html)
        for key in ('intro_online_title','intro_online_text','intro_review_title','intro_review_text','intro_confirmation'):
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
        form=DetailsForm(self.public_data,quote=self.quote,labels=self.cfg.wording['English'])
        self.assertTrue(form.is_valid(),form.errors)
        data,result=validated_calculation(self.option,form.cleaned_data)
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

    def test_email_context_has_per_option_link_and_one_explanation(self):
        from .views import _quote_preview_context
        from django.template.loader import render_to_string
        self.link.delete()
        context=_quote_preview_context(self.quote,is_email=True)
        html=render_to_string('quotes/quote_preview.html',context)
        self.assertIn('/customer-booking/',html)
        self.assertEqual(html.count(self.cfg.wording['English']['intro']),1)
        self.assertFalse(any(b.block_key in ('ORDER_DETAILS','BOOKING_PROCESS') for b in context['blocks']))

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
            self.assertIn('background:#ffce55;color:#132e42',html)
            self.assertIn('font-size:22px',html)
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
