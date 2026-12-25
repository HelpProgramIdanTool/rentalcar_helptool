from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from customers.models import Customer
from suppliers.models import Supplier, VehicleGroup
from .attention import attention_bookings
from .models import Booking, SupplierEmailDelivery


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class AttentionQueueTests(TestCase):
    def test_employee_order_badge_identifies_voucher_recipient(self):
        from employees.models import Employee
        employee = Employee.objects.create(first_name='TEST-EMPLOYEE', last_name='TEST-LAST',
            role=Employee.Role.OPERATOR, email='worker@example.invalid')
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, order_source='EMPLOYEE',
            salesperson_employee=employee)
        response = self.client.get(self.url)
        self.assertContains(response, 'data-employee-order')
        self.assertContains(response, 'TEST-EMPLOYEE TEST-LAST')
        self.assertContains(response, 'mailto:worker@example.invalid')
        self.assertContains(response, 'Полученный от прокатной фирмы ваучер нужно передать работнику.')

    def test_self_order_is_not_labelled_employee_even_if_employee_created_it(self):
        from employees.models import Employee
        employee = Employee.objects.create(first_name='TEST-CREATOR', last_name='TEST-LAST', role=Employee.Role.OPERATOR)
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, order_source='SELF', created_by_employee=employee)
        self.assertNotContains(self.client.get(self.url), 'data-employee-order')

    def test_employee_order_uses_creator_if_responsible_employee_missing(self):
        from employees.models import Employee
        employee = Employee.objects.create(first_name='TEST-CREATOR', last_name='TEST-LAST', role=Employee.Role.OPERATOR)
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, order_source='EMPLOYEE', created_by_employee=employee)
        self.assertContains(self.client.get(self.url), 'TEST-CREATOR TEST-LAST')

    def setUp(self):
        self.user = get_user_model().objects.create_user(username='owner', is_staff=True)
        self.other = get_user_model().objects.create_user(username='employee')
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(supplier_code='ATTENTION', supplier_name='Invented supplier')
        self.customer = Customer.objects.create(first_name='Invented customer')
        self.url = reverse('quotes:attention_queue')

    def booking(self, **kwargs):
        return Booking.objects.create(supplier=self.supplier, customer=self.customer,
            manual_vehicle_price_gross=Decimal('100'), manual_price_override_reason='Invented price',
            **kwargs)

    def pending(self):
        booking = self.booking(status=Booking.Status.UPDATE_PENDING, supplier_booking_number='TEST-123')
        SupplierEmailDelivery.objects.create(booking=booking, token=uuid4(), status='MANUAL',
            sent_at=timezone.now(), recipient='supplier@example.com', subject='Invented update', body='Test')
        return booking

    def test_queue_shows_ordered_class_code_and_imported_class(self):
        group = VehicleGroup.objects.create(supplier=self.supplier, group_code='TEST-A',
            group_name='Internal group', customer_name_en='Test automatic')
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, vehicle_group=group)
        self.booking(status=Booking.Status.UPDATE_PENDING,
            source_quote_snapshot={'historical_import': {'raw': {'D': 'Test historical class'}}})
        self.booking(status=Booking.Status.WAITING_CONFIRMATION)
        response = self.client.get(self.url)
        self.assertContains(response, 'Класс автомобиля:</strong> <bdi>Test automatic (TEST-A)</bdi>')
        self.assertContains(response, 'Класс автомобиля:</strong> <bdi>Test historical class</bdi>')
        self.assertContains(response, 'Класс автомобиля:</strong> не указан')

    def test_queue_excludes_drafts_cancelled_archived_and_confirmed(self):
        for status in [Booking.Status.DRAFT, Booking.Status.CANCELLED, Booking.Status.CONFIRMED]:
            self.booking(status=status)
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, is_archived=True)
        waiting = self.booking(status=Booking.Status.WAITING_CONFIRMATION)
        pending = self.pending()
        self.assertEqual(set(attention_bookings(self.user).values_list('pk', flat=True)), {waiting.pk, pending.pk})
        response = self.client.get(self.url)
        self.assertContains(response, 'Требуют внимания — 2')
        self.assertEqual(response.context['booking_attention_count'], 2)

    def test_number_confirmation_preserves_price_and_records_actor(self):
        booking = self.booking(status=Booking.Status.WAITING_CONFIRMATION)
        response = self.client.post(self.url, {'booking_id': booking.pk, 'supplier_booking_number': 'NEW-123'})
        self.assertRedirects(response, self.url)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(booking.total_price_gross, Decimal('100'))
        self.assertEqual(booking.confirmed_by_user, self.user)
        self.assertEqual(attention_bookings(self.user).count(), 0)
        self.assertTrue(booking.history_events.filter(changes__operator_user_id=self.user.pk).exists())

    def test_change_requires_confirmation_but_voucher_is_optional(self):
        booking = self.pending()
        # A previous voucher must not count as confirmation of a later request.
        from .models import BookingVoucher
        voucher = BookingVoucher.objects.create(booking=booking,
            file=SimpleUploadedFile('old.pdf', b'%PDF-1.4 old'), original_filename='old.pdf')
        BookingVoucher.objects.filter(pk=voucher.pk).update(received_at=timezone.now()-timezone.timedelta(days=1))
        data = {'booking_id': booking.pk, 'supplier_booking_number': 'TEST-123', 'verified': 'yes'}
        data.pop('verified')
        self.assertContains(self.client.post(self.url, data), 'Отметьте, что поставщик подтвердил изменения')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.UPDATE_PENDING)
        self.assertEqual(booking.vouchers.count(), 1)
        data.update(verified='yes')
        self.assertRedirects(self.client.post(self.url, data), self.url)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(booking.vouchers.count(), 1)
        self.assertTrue(booking.history_events.filter(changes__supplier_changes_confirmed=True).exists())
        self.assertEqual(booking.total_price_gross, Decimal('100'))

    def test_duplicate_number_and_invalid_file_leave_order_pending(self):
        self.booking(supplier_booking_number='TAKEN')
        booking = self.pending()
        data = {'booking_id': booking.pk, 'supplier_booking_number': 'taken', 'verified': 'yes'}
        self.assertContains(self.client.post(self.url, data), 'Проверьте дубликат')
        data.update(supplier_booking_number='TEST-123', file=SimpleUploadedFile('fake.pdf', b'bad'))
        self.assertContains(self.client.post(self.url, data), 'Загрузите PDF')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.UPDATE_PENDING)
        self.assertFalse(booking.vouchers.exists())

    def test_employee_queue_and_post_are_limited_to_own_orders(self):
        mine = self.booking(status=Booking.Status.WAITING_CONFIRMATION, created_by_user=self.other)
        foreign = self.booking(status=Booking.Status.WAITING_CONFIRMATION, created_by_user=self.user)
        self.client.force_login(self.other)
        self.assertEqual(list(attention_bookings(self.other)), [mine])
        self.assertEqual(self.client.post(self.url, {'booking_id': foreign.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.url).context['booking_attention_count'], 1)

    def test_login_and_csrf_are_required(self):
        from django.test import Client
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, {}).status_code, 403)

    def test_existing_fresh_voucher_can_be_verified_and_double_post_is_safe(self):
        from .models import BookingVoucher
        booking = self.pending()
        BookingVoucher.objects.create(booking=booking,
            file=SimpleUploadedFile('fresh.pdf', b'%PDF-1.4 new'), original_filename='fresh.pdf')
        data = {'booking_id': booking.pk, 'supplier_booking_number': 'TEST-123', 'verified': 'yes'}
        self.assertRedirects(self.client.post(self.url, data), self.url)
        event_count = booking.history_events.count()
        self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.assertEqual(booking.history_events.count(), event_count)

    def test_staff_employee_still_only_sees_own_queue_and_inactive_sees_none(self):
        from employees.models import Employee
        employee = Employee.objects.create(login_user=self.other, first_name='Test', last_name='Employee',
            role=Employee.Role.OPERATOR)
        self.other.is_staff = True
        self.other.save(update_fields=['is_staff'])
        mine = self.booking(status=Booking.Status.UPDATE_PENDING, salesperson_employee=employee)
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, created_by_user=self.user)
        self.assertEqual(list(attention_bookings(self.other)), [mine])
        employee.status = Employee.Status.INACTIVE
        employee.save(update_fields=['status'])
        self.assertFalse(attention_bookings(self.other).exists())

    def test_home_shows_counter_and_each_booking_counts_once(self):
        self.booking(status=Booking.Status.UPDATE_PENDING, supplier_booking_number='')
        response = self.client.get(reverse('quotes:home'))
        self.assertEqual(response.context['booking_attention_count'], 1)
        self.assertContains(response, reverse('quotes:attention_queue'))
        self.assertContains(response, '<strong class="app-attention-count has-attention">1</strong>', html=True)

    def test_queue_shows_order_email_and_all_driver_names(self):
        from .models import BookingDriver
        booking = self.booking(status=Booking.Status.WAITING_CONFIRMATION,
            customer_email_snapshot='saved-order@example.com')
        self.customer.email = 'changed-customer@example.com'
        self.customer.save()
        BookingDriver.objects.create(booking=booking, first_name='TEST-MAIN', last_name='DRIVER',
            role=BookingDriver.Role.MAIN)
        BookingDriver.objects.create(booking=booking, first_name='TEST-SECOND', last_name='DRIVER',
            role=BookingDriver.Role.ADDITIONAL, display_order=2)
        Booking.objects.filter(pk=booking.pk).update(customer_email_snapshot='saved-order@example.com')
        response = self.client.get(self.url)
        self.assertContains(response, 'saved-order@example.com')
        self.assertNotContains(response, 'changed-customer@example.com')
        self.assertContains(response, 'TEST-MAIN DRIVER')
        self.assertContains(response, 'TEST-SECOND DRIVER')

    def test_queue_explains_missing_contact_and_drivers(self):
        self.booking(status=Booking.Status.WAITING_CONFIRMATION, customer_email_snapshot='')
        response = self.client.get(self.url)
        self.assertContains(response, 'не указан')
        self.assertContains(response, 'не указаны')

    def test_duplicate_warning_identifies_existing_order_and_preserves_input(self):
        from .models import BookingDriver
        existing = self.booking(supplier_booking_number='EXISTING-123', status=Booking.Status.CONFIRMED)
        BookingDriver.objects.create(booking=existing, first_name='TEST-EXISTING', last_name='DRIVER',
            role=BookingDriver.Role.MAIN)
        Booking.objects.filter(pk=existing.pk).update(customer_name_snapshot='TEST-EXISTING-CLIENT',
            customer_email_snapshot='existing-order@example.com',
            pickup_datetime=timezone.make_aware(timezone.datetime(2026, 11, 1, 10)),
            return_datetime=timezone.make_aware(timezone.datetime(2026, 11, 3, 10)))
        waiting = self.booking(status=Booking.Status.WAITING_CONFIRMATION)
        response = self.client.post(self.url, {'booking_id': waiting.pk,
            'supplier_booking_number': 'existing-123'})
        self.assertContains(response, 'В нашей базе')
        self.assertContains(response, reverse('quotes:booking_detail', args=[existing.pk]))
        self.assertContains(response, 'TEST-EXISTING-CLIENT')
        self.assertContains(response, 'TEST-EXISTING DRIVER')
        self.assertContains(response, 'existing-order@example.com')
        self.assertContains(response, '01.11.2026')
        self.assertContains(response, 'value="existing-123"')
        waiting.refresh_from_db()
        self.assertEqual(waiting.supplier_booking_number, '')
        self.assertEqual(waiting.status, Booking.Status.WAITING_CONFIRMATION)

    def test_duplicate_warning_does_not_expose_another_employees_order(self):
        existing = self.booking(supplier_booking_number='PRIVATE-123', created_by_user=self.user)
        Booking.objects.filter(pk=existing.pk).update(customer_email_snapshot='private-order@example.com')
        waiting = self.booking(status=Booking.Status.WAITING_CONFIRMATION, created_by_user=self.other)
        self.client.force_login(self.other)
        response = self.client.post(self.url, {'booking_id': waiting.pk,
            'supplier_booking_number': 'PRIVATE-123'})
        self.assertContains(response, 'к которой у вас нет доступа')
        self.assertNotContains(response, 'private-order@example.com')
        self.assertNotContains(response, reverse('quotes:booking_detail', args=[existing.pk]))

    def test_error_stays_on_submitted_page(self):
        self.booking(supplier_booking_number='TAKEN')
        for _ in range(31):
            waiting = self.booking(status=Booking.Status.WAITING_CONFIRMATION)
        response = self.client.post(self.url + '?page=2', {'booking_id': waiting.pk,
            'supplier_booking_number': 'TAKEN'})
        self.assertEqual(response.context['page_obj'].number, 2)
        self.assertContains(response, 'value="TAKEN"')
        self.assertContains(response, f'?page=2#booking-{waiting.pk}')
