import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from . import test_server_workspace as server_fixtures
from .models import PartnerAccess, PartnerWorkspaceRecord, PortalConfiguration

class CopyRecipientsTests(SimpleTestCase):
    def test_owner_and_partner_get_copies_without_duplicate_recipients(self):
        from .live_workspace import copy_recipients
        self.assertEqual(copy_recipients(['supplier@example.invalid'],'owner@example.invalid','partner@example.invalid'),['owner@example.invalid','partner@example.invalid'])
        self.assertEqual(copy_recipients(['OWNER@example.invalid'],'owner@example.invalid','partner@example.invalid'),['partner@example.invalid'])
        self.assertEqual(copy_recipients([],'owner@example.invalid','OWNER@example.invalid'),['owner@example.invalid'])

@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class LiveWorkspaceTests(TestCase):
    def setUp(self):
        server_fixtures.ServerWorkspaceTests.setUp(self)
        self.partner.is_test=False;self.partner.save(update_fields=['is_test'])
        config=PortalConfiguration.objects.first();config.workspace_copy_email='owner@example.invalid';config.save()
        self.supplier.booking_email='supplier@example.invalid';self.supplier.save(update_fields=['booking_email'])
    trip_data=server_fixtures.ServerWorkspaceTests.trip_data
    action=server_fixtures.ServerWorkspaceTests.action
    quote=server_fixtures.ServerWorkspaceTests.quote

    def order(self,quote):
        return self.action(action='order',id=quote['id'],option=str(self.group.pk),details={
            'driver_name':'TEST DRIVER','phone':'0000','email':'driver@example.invalid'})

    def test_repeated_manual_posts_with_or_without_a_token_send_one_email(self):
        request = {'action': 'manual', 'trip': self.trip_data(), 'message': 'TEST MANUAL REQUEST'}
        token = str(uuid4())
        saved = self.action(**request, submission_id=token).json()
        self.assertFalse(saved['duplicate'])
        for retry_token in [token, '', str(uuid4()), '', token, str(uuid4())]:
            response = self.action(**request, submission_id=retry_token)
            self.assertEqual(response.status_code, 200)
            repeat = response.json()
            self.assertTrue(repeat['duplicate'])
            self.assertEqual(repeat['record']['number'], saved['record']['number'])
        self.assertEqual(PartnerWorkspaceRecord.objects.filter(kind='MANUAL').count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(saved['record']['number'], mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ['owner@example.invalid'])

    def test_same_token_survives_the_repeat_window_but_cannot_change_the_request(self):
        token = str(uuid4())
        request = {'action': 'manual', 'trip': self.trip_data(), 'submission_id': token}
        first = self.action(**request, message='TEST REQUEST ONE').json()['record']
        PartnerWorkspaceRecord.objects.filter(pk=first['id']).update(created_at=timezone.now() - timedelta(minutes=6))
        repeat = self.action(**request, message='TEST REQUEST ONE').json()
        self.assertEqual(repeat['record']['id'], first['id'])
        self.assertEqual(self.action(**request, message='TEST REQUEST TWO').status_code, 400)
        self.assertEqual(len(mail.outbox), 1)

    def test_new_manual_request_can_be_sent_and_partner_requests_are_independent(self):
        base = {'action': 'manual', 'trip': self.trip_data()}
        self.action(**base, message='TEST REQUEST ONE')
        second = self.action(**base, message='TEST REQUEST TWO').json()
        self.assertFalse(second['duplicate'])
        self.other.is_test = False
        self.other.save(update_fields=['is_test'])
        self.client.force_login(self.other_user)
        other = self.action(**base, message='TEST REQUEST TWO').json()
        self.assertFalse(other['duplicate'])
        self.assertEqual(PartnerWorkspaceRecord.objects.filter(kind='MANUAL').count(), 3)
        self.assertEqual(len(mail.outbox), 3)

    def test_manual_email_failure_keeps_the_request_and_does_not_repeat_the_attempt(self):
        request = {'action': 'manual', 'trip': self.trip_data(), 'message': 'TEST REQUEST'}
        with patch('partners.live_workspace.EmailMultiAlternatives.send', side_effect=OSError('TEST MAIL ERROR')) as send:
            response = self.action(**request)
            self.assertEqual(response.status_code, 200)
            record_id = response.json()['record']['id']
            repeat = self.action(**request).json()
            self.assertEqual(repeat['record']['id'], record_id)
            self.assertTrue(repeat['duplicate'])
        send.assert_called_once()
        record = PartnerWorkspaceRecord.objects.get(pk=record_id)
        self.assertEqual(record.details['notification_state'], 'UNCONFIRMED')
        self.assertFalse(record.details['mail_sent'])

    def test_live_quote_persists_and_sends_only_on_explicit_action_with_owner_copy(self):
        quote=self.quote()
        record=PartnerWorkspaceRecord.objects.get(pk=quote['id'])
        self.assertFalse(record.is_test)
        self.assertIsNotNone(record.draft.quote_id)
        self.assertFalse(record.number.startswith('TEST-'))
        self.assertEqual(len(mail.outbox),0)
        response=self.action(action='send_offer',id=quote['id'],send_customer=True,customer_email='customer@example.invalid')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(len(mail.outbox),2)
        self.assertEqual({m.to[0] for m in mail.outbox},{self.partner.email,'customer@example.invalid'})
        for message in mail.outbox:
            self.assertEqual(message.bcc,['owner@example.invalid'])
            self.assertIn('[PARTNER',message.subject)
        self.action(action='send_offer',id=quote['id'],send_customer=True,customer_email='customer@example.invalid')
        self.assertEqual(len(mail.outbox),2)

    def test_live_order_uses_native_booking_frozen_price_and_does_not_duplicate(self):
        quote=self.quote()
        quoted=Decimal(quote['options'][0]['total'])
        self.rate.daily_rate_gross+=Decimal('100');self.rate.save()
        response=self.order(quote)
        self.assertEqual(response.status_code,200,response.content)
        order=response.json()['record']
        record=PartnerWorkspaceRecord.objects.get(pk=order['id'])
        self.assertIsNotNone(record.booking_id)
        self.assertEqual(record.booking.total_price_gross,quoted)
        self.assertEqual(record.booking.status,'WAITING_CONFIRMATION')
        self.assertEqual(record.details['sent_copies'],['owner@example.invalid',self.partner.email])
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,['supplier@example.invalid'])
        self.assertEqual(mail.outbox[0].bcc,['owner@example.invalid',self.partner.email])
        self.assertIn('TEST DRIVER',mail.outbox[0].body)
        self.order(quote)
        self.assertEqual(len(mail.outbox),1)
        from bookings.models import Booking
        self.assertEqual(Booking.all_objects.count(),1)
        record.booking.status='CONFIRMED';record.booking.supplier_booking_number='TEST-RES-001';record.booking.save(update_fields=['status','supplier_booking_number'])
        rows=self.client.get(reverse('partners:workspace_records')).json()['records']
        saved=next(row for row in rows if row['kind']=='ORDER')
        self.assertEqual(saved['status'],'CONFIRMED')
        self.assertEqual(saved['details']['supplier_booking_number'],'TEST-RES-001')

    def test_send_failure_keeps_one_native_order_and_does_not_claim_sent(self):
        quote=self.quote()
        with patch('partners.live_workspace.EmailMultiAlternatives.send',side_effect=OSError('TEST ERROR')):
            response=self.order(quote)
        self.assertEqual(response.status_code,200,response.content)
        record=PartnerWorkspaceRecord.objects.get(pk=response.json()['record']['id'])
        self.assertEqual(record.status,'SEND_FAILED')
        self.assertFalse(record.details['mail_sent'])
        self.assertEqual(record.booking.status,'DRAFT')
        self.assertEqual(record.booking.supplier_deliveries.get().status,'FAILED')
        self.order(quote)
        self.assertEqual(len(mail.outbox),0)

    def test_protected_extra_price_survives_a_supplier_rate_change(self):
        from suppliers.models import SupplierExtra,SupplierExtraRate
        extra=SupplierExtra.objects.create(supplier=self.supplier,extra_code='TEST_FIXED',name='TEST SERVICE',is_mandatory=True)
        rate=SupplierExtraRate.objects.create(extra=extra,calculation_type='PER_RENTAL',amount_gross=Decimal('20'),valid_from=self.pickup.date())
        quote=self.quote()
        quoted=Decimal(quote['options'][0]['total'])
        rate.amount_gross=Decimal('200');rate.currency='EUR';rate.save()
        response=self.order(quote)
        self.assertEqual(response.status_code,200,response.content)
        record=PartnerWorkspaceRecord.objects.get(pk=response.json()['record']['id'])
        self.assertEqual(record.booking.total_price_gross,quoted)
        saved=record.booking.extras.get(extra=extra)
        self.assertEqual(saved.calculated_price_gross,Decimal('20'))
        self.assertEqual(saved.unit_price_gross_snapshot,Decimal('20'))
        self.assertEqual(saved.currency_snapshot,'PLN')

    def test_changes_go_to_owner_and_other_partners_cannot_read_or_send(self):
        quote=self.quote();order=self.order(quote).json()['record']
        response=self.action(action='cancel',id=order['id'],message='TEST CANCEL')
        self.assertEqual(response.status_code,200)
        self.assertEqual(mail.outbox[-1].to,['owner@example.invalid'])
        record=PartnerWorkspaceRecord.objects.get(pk=order['id'])
        self.assertEqual(record.booking.status,'WAITING_CONFIRMATION')
        self.client.force_login(self.other_user)
        self.assertEqual(self.action(action='send_offer',id=quote['id']).status_code,404)
        self.assertEqual(self.client.get(reverse('partners:workspace_records')).json()['records'],[])

    def test_create_command_creates_normal_partner_without_email_or_global_privileges(self):
        output=io.StringIO()
        call_command('create_partner',email='new@example.invalid',name='TEST PARTNER',owner_copy='owner@example.invalid',stdout=output)
        partner=PartnerAccess.objects.get(email='new@example.invalid')
        password=output.getvalue().split('PASSWORD: ')[1].splitlines()[0]
        self.assertTrue(partner.user.check_password(password))
        self.assertFalse(partner.is_test);self.assertFalse(partner.user.is_staff);self.assertFalse(partner.user.is_superuser)
        output=io.StringIO();call_command('create_partner',email='new@example.invalid',name='TEST PARTNER',stdout=output)
        self.assertNotIn('PASSWORD:',output.getvalue())
        self.assertEqual(len(mail.outbox),0)
