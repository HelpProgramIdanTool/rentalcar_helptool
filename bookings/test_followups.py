from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from customers.models import Customer
from quotes.models import Quote
from quotes.views import _quote_preview_context
from suppliers.models import Supplier

from .customer_flags import phone_key
from .models import Booking, BookingAmendment, BookingTask, BookingTaskFile


class ReminderDateTests(SimpleTestCase):
    def test_reminder_uses_day_first_even_in_english(self):
        from datetime import date
        from django.utils.translation import override
        from .followups import TaskForm

        with override('en'):
            for value in ('2026-12-27', '27.12.2026', '27-12-2026'):
                form = TaskForm({'task-due': value}, prefix='task')
                self.assertIn('value="27.12.2026"', str(form['due']))
                self.assertIn('data-dotted-date', str(form['due']))
                form.is_valid()
                self.assertEqual(form.cleaned_data['due'], date(2026, 12, 27))
            self.assertIn('due', TaskForm({'due': '31.02.2026'}).errors)


class PhoneKeyTests(SimpleTestCase):
    def test_mobile_formats_and_short_numbers(self):
        for number in ['050-123-4567', '972 50 1234567+', '00972-50-1234567']:
            self.assertEqual(phone_key(number), phone_key('+972501234567'))
        for number in ['', None, '1234']:
            self.assertFalse(phone_key(number))


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class FollowUpTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='operator')
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(supplier_code='TASK', supplier_name='Test supplier')
        self.customer = Customer.objects.create(first_name='Test', email='test@example.com', phone_1='0501234567')
        self.booking = self.new_order()
        self.url = reverse('quotes:booking_detail', args=[self.booking.pk])
        self.queue = reverse('quotes:attention_queue')
        self.lookup = reverse('quotes:customer_lookup')
        self.today = timezone.localdate()

    def new_order(self, customer=None):
        return Booking.objects.create(supplier=self.supplier, customer=customer or self.customer,
            created_by_user=self.user, status=Booking.Status.COMPLETED,
            manual_vehicle_price_gross=Decimal('300'), manual_price_override_reason='Test')

    def save_task(self, due, name='receipt.pdf', task=None):
        return self.client.post(self.url, {'task_action': 'save' if task else 'create',
            'task_id': task.pk if task else '', 'kind': BookingTask.Kind.EXPENSE,
            'description': 'AdBlue test <internal>', 'due': due.isoformat(),
            'file': SimpleUploadedFile(name, b'%PDF-1.4 Test')})

    def test_private_note_follows_customer_without_creating_a_task(self):
        Booking.objects.filter(pk=self.booking.pk).update(supplier_booking_number='EXAMPLE-123')
        response = self.client.post(self.url, {'task_action': 'note', 'note-text': 'מרוצה מאוד <test>'})
        self.assertRedirects(response, self.url + '#customer-notes')
        self.assertContains(self.client.get(self.url), 'מרוצה מאוד &lt;test&gt;')
        self.assertFalse(self.booking.followups.exists())
        self.assertNotContains(self.client.get(self.queue), 'מרוצה מאוד')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.COMPLETED)
        Booking.objects.filter(pk=self.booking.pk).update(supplier_booking_number='NEW')
        for contact in [{'email':'TEST@example.com'}, {'phone':'+972-50-1234567'}]:
            result = self.client.get(self.lookup, contact).json()
            self.assertFalse(result['no_show'])
            for value in ['מרוצה מאוד &lt;test&gt;', self.supplier.supplier_name, 'EXAMPLE-123',
                          self.booking.booking_number, self.url + '#note-']:
                self.assertIn(value, result['flags_html'])
        other = self.new_order()
        self.assertContains(self.client.get(reverse('quotes:booking_detail', args=[other.pk])), 'מרוצה מאוד')
        start = timezone.now() + timedelta(days=30)
        quote = Quote.objects.create(customer=self.customer, pickup_datetime=start, return_datetime=start+timedelta(days=2))
        self.assertContains(self.client.get(reverse('quotes:quote_preview', args=[quote.quote_number])), 'מרוצה מאוד')
        ctx = _quote_preview_context(quote, is_email=True)
        for template in ['quotes/quote_preview.html', 'quotes/quote_email.txt']:
            self.assertNotIn('מרוצה מאוד', render_to_string(template, ctx))

    def test_note_validation_and_scope(self):
        for value in ['   ', 'x'*501]:
            result = self.client.post(self.url, {'task_action':'note', 'note-text':value})
            self.assertTrue(result.context['note_form'].errors)
        self.assertFalse(self.booking.customer_notes.exists())
        data = {'task_action':'note', 'note-text':'private test feedback'}
        self.client.post(self.url, data)
        self.assertNotIn('flags_html', self.client.get(self.lookup, {'email':'other@example.com'}).json())
        self.client.force_login(get_user_model().objects.create_user(username='other'))
        self.assertNotContains(self.client.get(self.url), 'private test feedback')
        self.assertNotIn('flags_html', self.client.get(self.lookup, {'email':self.customer.email}).json())
        self.assertEqual(self.client.post(self.url, data).status_code, 404)

    def test_reminder_and_receipts_after_return(self):
        self.assertRedirects(self.save_task(self.today + timedelta(days=2)), self.url + '#followups')
        task = self.booking.followups.get()
        queue = self.client.get(self.queue)
        self.assertContains(queue, 'AdBlue test')
        self.assertEqual(queue.context['booking_attention_count'], 0)
        self.assertEqual(list(queue.context['future_tasks']), [task])
        self.assertEqual(self.save_task(self.today, 'second.pdf', task).status_code, 302)
        queue = self.client.get(self.queue)
        self.assertEqual(queue.context['booking_attention_count'], 1)
        self.assertEqual(list(queue.context['due_tasks']), [task])
        self.assertEqual(task.attachments.count(), 2)
        self.assertFalse(self.booking.vouchers.exists())
        doc = task.attachments.first()
        self.assertNotIn(doc.filename, doc.file.name)
        response = self.client.get(reverse('quotes:download_task_file', args=[self.booking.pk, doc.pk]))
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4 Test')
        self.assertEqual(self.client.post(self.url, {'task_action': 'resolve',
            'task_id': task.pk, 'outcome': 'Refunded'}).status_code, 302)
        self.assertNotContains(self.client.get(self.queue), 'AdBlue test')
        self.assertContains(self.client.get(self.url), 'second.pdf')
        other = self.new_order()
        page = self.client.get(reverse('quotes:booking_detail', args=[other.pk]))
        self.assertContains(page, 'Refunded')
        self.assertContains(page, 'AdBlue test &lt;internal&gt;')
        self.assertEqual(self.client.post(self.url, {'task_action': 'reopen', 'task_id': task.pk}).status_code, 302)
        self.assertEqual(self.client.get(self.queue).context['booking_attention_count'], 1)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.COMPLETED)
        self.assertEqual(self.booking.total_price_gross, Decimal('300'))
        self.assertEqual(self.client.get(self.url).context['change_count'], 0)

    def test_invalid_upload_cross_order_and_operator_isolation(self):
        self.assertContains(self.save_task(self.today, 'bad.exe'), 'PDF, JPG')
        self.assertFalse(BookingTask.objects.exists())
        self.save_task(self.today - timedelta(days=1))
        doc = BookingTaskFile.objects.get()
        other = self.new_order()
        action = {'task_action': 'resolve', 'task_id': doc.task_id}
        self.assertEqual(self.client.post(reverse('quotes:booking_detail', args=[other.pk]), action).status_code, 404)
        self.assertEqual(self.client.get(reverse('quotes:download_task_file', args=[other.pk, doc.pk])).status_code, 404)
        self.assertContains(self.client.get(self.queue), 'task-late')
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.NO_SHOW)
        self.client.force_login(get_user_model().objects.create_user(username='outsider'))
        self.assertNotContains(self.client.get(self.queue), 'AdBlue test')
        self.assertNotContains(self.client.get(self.url), 'AdBlue test')
        self.assertEqual(self.client.post(self.url, action).status_code, 404)
        self.assertEqual(self.client.get(reverse('quotes:download_task_file', args=[self.booking.pk, doc.pk])).status_code, 404)
        self.assertNotIn('flags_html', self.client.get(self.lookup, {'email': self.customer.email}).json())
        self.assertIsNone(BookingTask.objects.get().resolved_at)

    def test_no_show_and_issue_flags_never_in_client_letter(self):
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.NO_SHOW)
        for contact in [{'email': 'TEST@example.com'}, {'phone': '+972-50-1234567'}]:
            data = self.client.get(self.lookup, contact).json()
            self.assertTrue(data['no_show'])
            self.assertIn('NO SHOW', data['flags_html'])
            self.assertIn(self.booking.booking_number, data['flags_html'])
        self.assertNotIn('flags_html', self.client.get(self.lookup, {'phone': '1234567'}).json())
        self.save_task(self.today)
        new_customer = Customer.objects.create(first_name='Test', phone_1='972-50-123-4567+')
        start = timezone.now() + timedelta(days=30)
        quote = Quote.objects.create(customer=new_customer, pickup_datetime=start, return_datetime=start+timedelta(days=2))
        preview = self.client.get(reverse('quotes:quote_preview', args=[quote.quote_number]))
        self.assertContains(preview, 'NO SHOW')
        self.assertContains(preview, 'AdBlue test')
        self.assertTrue(preview.context['customer_flags']['possible'])
        html = render_to_string('quotes/quote_preview.html', _quote_preview_context(quote, is_email=True))
        for private in ('NO SHOW', 'AdBlue test', 'client-flags', 'Правок оферты'):
            self.assertNotIn(private, html)
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.SETTLED)
        data = self.client.get(self.lookup, {'email': self.customer.email}).json()
        self.assertFalse(data['no_show'])
        self.assertIn('AdBlue test', data['flags_html'])
        self.assertContains(self.client.get(self.queue), 'AdBlue test')

    def test_change_count_includes_supplier_switch_once_but_not_cancellation(self):
        for kinds in [['UPDATE'], ['CANCEL', 'NEW'], ['CANCEL_BOOKING']]:
            BookingAmendment.objects.create(booking=self.booking, before={}, after={'test': True},
                created_by=self.user, messages=[{'kind': kind} for kind in kinds])
        self.assertEqual(self.client.get(self.url).context['change_count'], 2)
        row = self.client.get(reverse('quotes:booking_list')).context['page_obj'][0]
        self.assertEqual(row.change_count, 2)

    def test_lists_show_only_accessible_client_issues(self):
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.NO_SHOW)
        self.save_task(self.today)
        self.new_order()
        start = timezone.now() + timedelta(days=30)
        quote = Quote.objects.create(customer=self.customer, pickup_datetime=start, return_datetime=start+timedelta(days=2))
        quote.edits.create(section='letter', actor=self.user)
        for route in ['quotes:quote_list', 'quotes:booking_list']:
            page = self.client.get(reverse(route))
            self.assertContains(page, 'NO SHOW')
            self.assertTrue(page.context['page_obj'][0].has_open_tasks)
        self.assertEqual(self.client.get(reverse('quotes:quote_list')).context['page_obj'][0].edit_count, 1)
        self.client.force_login(get_user_model().objects.create_user(username='other'))
        self.assertNotContains(self.client.get(reverse('quotes:quote_list')), 'NO SHOW')
