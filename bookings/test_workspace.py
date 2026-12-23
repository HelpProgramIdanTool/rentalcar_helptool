from decimal import Decimal
from types import SimpleNamespace

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from customers.models import Customer
from suppliers.models import Supplier
from .models import Booking, BookingHistoryEvent, BookingVoucher


@override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}})
class BookingWorkspaceTests(TestCase):
    def test_manual_booking_detail_locks_only_booking_not_optional_relations(self):
        from unittest.mock import patch
        from django.shortcuts import get_object_or_404
        from django.db.backends.postgresql.base import DatabaseWrapper
        captured = []

        def inspect_query(queryset, **kwargs):
            if getattr(queryset, 'model', None) is Booking:
                captured.append(queryset)
            return get_object_or_404(queryset, **kwargs)

        self.assertIsNone(self.booking.vehicle_group_id)
        self.assertIsNone(self.booking.source_quote_id)
        with patch('bookings.workspace.get_object_or_404', side_effect=inspect_query):
            self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(len(captured), 1)
        # Compile with the real PostgreSQL backend, without connecting to a server.
        connection = DatabaseWrapper({'ENGINE': 'django.db.backends.postgresql'}, alias='compile_only')
        with patch.object(connection, 'get_autocommit', return_value=False):
            sql, _ = captured[0].query.get_compiler(connection=connection).as_sql()
        self.assertIn('LEFT OUTER JOIN', sql)
        self.assertTrue(sql.endswith('FOR UPDATE OF "bookings_booking"'), sql)

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="operator")
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(supplier_code="WORKSPACE", supplier_name="Test supplier", booking_email="supplier@example.com")
        customer = Customer.objects.create(first_name="Test", email="test@example.com")
        self.booking = Booking.objects.create(supplier=self.supplier, customer=customer,
            manual_vehicle_price_gross=Decimal("300"), manual_price_override_reason="Test")
        self.url = reverse("quotes:booking_detail", args=[self.booking.pk])

    def test_voucher_versions_are_private_and_do_not_change_booking(self):
        with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            upload_url = reverse("quotes:upload_voucher", args=[self.booking.pk])
            for filename, content in (("first.pdf", b"%PDF-1.4 first"), ("second.pdf", b"%PDF-1.4 second")):
                response = self.client.post(upload_url, {"file": SimpleUploadedFile(filename, content, content_type="application/pdf")})
                self.assertRedirects(response, self.url)
            self.assertEqual(BookingVoucher.objects.filter(booking=self.booking).count(), 2)
            first = BookingVoucher.objects.get(original_filename="first.pdf")
            self.assertNotIn("first.pdf", first.file.name)
            self.assertContains(self.client.get(self.url), "first.pdf")
            download_url = reverse("quotes:download_voucher", args=[self.booking.pk, first.pk])
            response = self.client.get(download_url)
            self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 first")
            self.assertIn("private", response["Cache-Control"])
            self.assertIn("no-store", response["Cache-Control"])
            self.client.logout()
            self.assertEqual(self.client.get(download_url).status_code, 302)
            self.client.force_login(self.user)
            other = Booking.objects.create(supplier=self.supplier, customer=self.booking.customer)
            self.assertEqual(self.client.get(reverse("quotes:download_voucher", args=[other.pk, first.pk])).status_code, 404)
            self.booking.refresh_from_db()
            self.assertEqual(self.booking.status, Booking.Status.DRAFT)
            self.assertEqual(self.booking.total_price_gross, Decimal("300"))
            self.assertTrue(self.booking.history_events.filter(description="Supplier voucher uploaded").exists())

    def test_hide_requires_confirmation_and_keeps_data_for_restore(self):
        url = reverse("quotes:archive_booking", args=[self.booking.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(Booking.objects.filter(pk=self.booking.pk).exists())
        self.assertEqual(self.client.post(url, {"action": "hide"}).status_code, 400)
        customer = self.booking.customer
        original_status = self.booking.status
        number = self.booking.booking_number
        self.client.post(url, {"action": "hide", "confirm": "yes"})
        self.assertFalse(Booking.objects.filter(pk=self.booking.pk).exists())
        hidden = Booking.all_objects.get(pk=self.booking.pk)
        self.assertEqual(hidden.status, original_status)
        self.assertTrue(hidden.history_events.exists())
        self.assertFalse(customer.bookings.filter(pk=hidden.pk).exists())
        self.assertNotContains(self.client.get(reverse("quotes:booking_list")), number)
        self.assertContains(self.client.get(reverse("quotes:booking_list") + "?archived=1"), number)
        self.assertRedirects(self.client.get(self.url), url)
        self.client.post(url, {"action": "restore", "confirm": "yes"})
        self.assertTrue(customer.bookings.filter(pk=hidden.pk).exists())
        self.assertContains(self.client.get(reverse("quotes:booking_list")), number)
        self.assertEqual(len(mail.outbox), 0)

    def test_hide_is_idempotent_and_does_not_hide_another_order(self):
        other = Booking.objects.create(supplier=self.supplier, customer=self.booking.customer)
        url = reverse("quotes:archive_booking", args=[self.booking.pk])
        for _ in range(2):
            self.client.post(url, {"action": "hide", "confirm": "yes"})
        self.assertTrue(Booking.objects.filter(pk=other.pk).exists())
        self.assertEqual(self.booking.history_events.filter(description="Ошибочный заказ скрыт").count(), 1)

    def test_hide_requires_login_and_csrf(self):
        from django.test import Client
        url = reverse("quotes:archive_booking", args=[self.booking.pk])
        self.client.logout()
        self.assertEqual(self.client.post(url, {"action": "hide", "confirm": "yes"}).status_code, 302)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.user)
        self.assertEqual(protected.post(url, {"action": "hide", "confirm": "yes"}).status_code, 403)
        self.assertTrue(Booking.objects.filter(pk=self.booking.pk).exists())

    def test_voucher_rejects_invalid_content_and_large_file(self):
        with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            url = reverse("quotes:upload_voucher", args=[self.booking.pk])
            self.client.post(url, {"file": SimpleUploadedFile("fake.pdf", b"<html>bad</html>")})
            self.client.post(url, {"file": SimpleUploadedFile("huge.pdf", b"%PDF-" + b"x" * (10 * 1024 * 1024))})
            self.assertFalse(BookingVoucher.objects.exists())

    def test_confirmed_booking_change_can_be_sent_manually_and_reconfirmed(self):
        self.booking.supplier_booking_number = "SAME-123"
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.save()
        message_url = reverse("quotes:supplier_message", args=[self.booking.pk]) + "?change=1"
        response = self.client.get(message_url)
        self.assertContains(response, "Change request SAME-123")
        self.assertContains(response, "updated voucher")
        token = response.context["send_token"]
        response = self.client.post(message_url, {
            "change_mode": "1", "action": "mark_manual", "send_token": token,
            "recipient": "supplier@example.com", "subject": "Change request SAME-123",
            "body": "Please change the return time and send an updated voucher.",
        })
        self.assertRedirects(response, self.url)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.UPDATE_PENDING)
        self.assertEqual(self.booking.supplier_booking_number, "SAME-123")
        self.assertEqual(self.booking.total_price_gross, Decimal("300"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.booking.supplier_deliveries.latest("pk").status, "MANUAL")
        self.client.post(self.url, {"supplier_booking_number": "SAME-123", "status": "CONFIRMED", "flight_number": ""})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)

    def test_change_message_requires_confirmed_booking(self):
        response = self.client.get(reverse("quotes:supplier_message", args=[self.booking.pk]) + "?change=1")
        self.assertContains(response, "Change request")
        post = self.client.post(reverse("quotes:supplier_message", args=[self.booking.pk]), {
            "change_mode": "1", "action": "mark_manual", "send_token": response.context["send_token"],
            "recipient": "supplier@example.com", "subject": "Change request", "body": "Change dates",
        })
        self.assertContains(post, "после подтверждения заказа")
        self.assertFalse(self.booking.supplier_deliveries.exists())

    def test_confirmed_booking_change_sent_from_system_waits_for_updated_confirmation(self):
        self.booking.supplier_booking_number = "SAME-456"
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.save()
        url = reverse("quotes:supplier_message", args=[self.booking.pk]) + "?change=1"
        token = self.client.get(url).context["send_token"]
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {
                "change_mode": "1", "action": "send", "send_token": token,
                "recipient": "supplier@example.com", "subject": "Change request SAME-456",
                "body": "Please change pickup time and confirm.",
            })
        self.assertRedirects(response, self.url)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.UPDATE_PENDING)
        self.assertEqual(self.booking.submission_email_status, '')
        self.assertEqual(self.booking.supplier_booking_number, "SAME-456")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].body, "Please change pickup time and confirm.")
        self.assertEqual(self.booking.supplier_deliveries.latest("pk").status, "SENT")

    def test_reservation_number_and_status_save_without_repricing(self):
        response = self.client.post(self.url, {"supplier_booking_number": "ABC-123", "status": "CONFIRMED"})
        self.assertRedirects(response, self.url)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.supplier_booking_number, "ABC-123")
        self.assertEqual(self.booking.status, "CONFIRMED")
        self.assertEqual(self.booking.confirmed_by_user, self.user)
        self.assertEqual(self.booking.total_price_gross, Decimal("300"))
        self.assertTrue(self.booking.history_events.filter(description="Reservation number/status updated").exists())
        self.assertTrue(self.booking.history_events.filter(
            event_type=BookingHistoryEvent.EventType.STATUS_CHANGED,
            old_status=Booking.Status.DRAFT,
            new_status=Booking.Status.CONFIRMED,
            changes__operator_user_id=self.user.pk,
        ).exists())
        self.assertContains(self.client.get(reverse("quotes:booking_list")), "Подтвердил: operator")
        detail = self.client.get(self.url)
        self.assertContains(detail, "История статусов")
        self.assertContains(detail, "Черновик → Подтверждён · operator")

    def test_booking_card_keeps_primary_actions_and_confirmation_links(self):
        Booking.objects.filter(pk=self.booking.pk).update(
            status=Booking.Status.CONFIRMED,
            supplier_booking_number="TEST-REF",
            source_quote_snapshot={"deposit": "0.00", "deposit_currency": "PLN", "request": {"driver_count": 2}},
        )
        response = self.client.get(self.url)
        self.assertContains(response, "booking_detail.css")
        self.assertContains(response, 'id="reservation-number"', count=1)
        self.assertContains(response, 'href="#reservation-number"')
        self.assertContains(response, "TEST-REF")
        self.assertContains(response, "Подтверждён")
        self.assertContains(response, "0,00 PLN")
        self.assertContains(response, "<dt>Водители</dt><dd>2</dd>", html=True)

        page = response.content.decode()
        primary, menu = page.split('<details class="booking-more">', 1)
        menu = menu.split("</details>", 1)[0]
        for action in ("booking_amendment_estimate", "edit_booking", "supplier_message"):
            self.assertIn(f'href="{reverse("quotes:" + action, args=[self.booking.pk])}"', primary)
        for action in ("cancel_booking", "archive_booking"):
            self.assertIn(f'href="{reverse("quotes:" + action, args=[self.booking.pk])}"', menu)
        self.assertIn(f'?clone={self.booking.pk}', menu)
        self.assertContains(response, reverse("quotes:upload_voucher", args=[self.booking.pk]))
        self.assertFalse(Booking.objects.get(pk=self.booking.pk).is_archived)
        self.assertEqual(len(mail.outbox), 0)

    def test_existing_booking_can_add_flight_number_without_repricing_or_sending(self):
        self.assertContains(self.client.get(self.url), 'name="flight_number"')
        response = self.client.post(self.url, {
            "supplier_booking_number": "", "status": "DRAFT", "flight_number": "LO123",
        })
        self.assertRedirects(response, self.url)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.flight_number, "LO123")
        self.assertEqual(self.booking.total_price_gross, Decimal("300"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(self.client.get(self.url), "LO123")

    def test_admin_confirmation_records_the_operator_too(self):
        from .admin import BookingAdmin

        self.booking.status = Booking.Status.CONFIRMED
        self.booking.supplier_booking_number = "TEST-123"
        BookingAdmin(Booking, admin.site).save_model(
            SimpleNamespace(user=self.user), self.booking, None, True,
        )
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.confirmed_by_user, self.user)

    def test_duplicate_supplier_number_is_rejected(self):
        Booking.objects.create(supplier=self.supplier, customer=self.booking.customer, supplier_booking_number="ABC-123")
        response = self.client.post(self.url, {"supplier_booking_number": " abc-123 ", "status": "CONFIRMED"})
        self.assertContains(response, "Проверьте дубликат")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.supplier_booking_number, "")

    def test_confirmation_requires_supplier_number(self):
        response = self.client.post(self.url, {"supplier_booking_number": "", "status": "CONFIRMED"})
        self.assertContains(response, "укажите номер резервации")

    def test_adding_supplier_number_automatically_confirms_without_repricing(self):
        for status in ('DRAFT', 'WAITING_CONFIRMATION', 'UPDATE_PENDING'):
            with self.subTest(status=status):
                Booking.objects.filter(pk=self.booking.pk).update(status=status,supplier_booking_number='')
                response=self.client.post(self.url, {'supplier_booking_number':'AUTO-123','status':status})
                self.assertEqual(response.status_code,302)
                self.booking.refresh_from_db()
                self.assertEqual(self.booking.status,'CONFIRMED')
                self.assertEqual(self.booking.confirmed_by_user,self.user)
                self.assertEqual(self.booking.total_price_gross,Decimal(300))
                self.assertTrue(self.booking.history_events.filter(old_status=status,new_status='CONFIRMED').exists())
        self.assertEqual(len(mail.outbox),0)

    def test_unchanged_number_does_not_confirm_pending_changes(self):
        Booking.objects.filter(pk=self.booking.pk).update(status='UPDATE_PENDING',supplier_booking_number='SAME')
        self.client.post(self.url, {'supplier_booking_number':'SAME','status':'UPDATE_PENDING','flight_number':'TEST'})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status,'UPDATE_PENDING')

    def test_entering_number_does_not_reopen_cancelled_booking_or_override_cancellation(self):
        for old_status in ('CANCELLED','DRAFT'):
            Booking.objects.filter(pk=self.booking.pk).update(status=old_status,supplier_booking_number='')
            self.client.post(self.url, {'supplier_booking_number':'CANCELLED-123','status':'CANCELLED'})
            self.booking.refresh_from_db()
            self.assertEqual(self.booking.status,'CANCELLED')

    def test_list_filters_by_reservation_and_status(self):
        self.client.post(self.url, {"supplier_booking_number": "ABC-123", "status": "CONFIRMED"})
        url = reverse("quotes:booking_list")
        self.assertContains(self.client.get(url, {"q": "ABC-123"}), self.booking.booking_number)
        self.assertNotContains(self.client.get(url, {"status": "CANCELLED"}), self.booking.booking_number)

    def test_flight_is_on_pickup_line_only(self):
        self.booking.flight_number = "lo2112"
        self.booking.source_quote_snapshot = {"request": {
            "pickup_city": "Kraków", "pickup_service": "AIRPORT",
            "return_city": "Kraków", "return_service": "AIRPORT",
        }}
        self.booking.save()
        response = self.client.get(reverse("quotes:supplier_message", args=[self.booking.pk]))
        body = response.context["body"]
        self.assertIn("Kraków Airport lo2112\n", body)
        self.assertEqual(body.count("lo2112"), 1)
        self.assertNotIn("Flight:", body)
        self.assertEqual(len(mail.outbox), 0)

    def test_supplier_draft_is_editable_and_does_not_send(self):
        response = self.client.get(reverse("quotes:supplier_message", args=[self.booking.pk]))
        self.assertContains(response, "supplier@example.com")
        self.assertContains(response, "supplier-body")
        self.assertContains(response, self.booking.booking_number)
        self.assertEqual(len(mail.outbox), 0)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "DRAFT")

    def test_workspace_requires_login(self):
        self.client.logout()
        for url in (self.url, reverse("quotes:booking_list"), reverse("quotes:supplier_message", args=[self.booking.pk])):
            self.assertEqual(self.client.get(url).status_code, 302)

    def test_supplier_message_draft_survives_reopening_without_sending(self):
        url = reverse("quotes:supplier_message", args=[self.booking.pk])
        response = self.client.post(url, {"recipient": "supplier@example.com", "subject": "Test request", "body": "Driver One // Driver Two\n5x100+50=550 // 120"})
        self.assertRedirects(response, url)
        response = self.client.get(url)
        self.assertEqual(response.context["body"], "Driver One // Driver Two\n5x100+50=550 // 120")
        self.assertEqual(len(mail.outbox), 0)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "DRAFT")
        self.assertEqual(self.booking.total_price_gross, Decimal("300"))

    def test_supplier_subject_uses_drivers_and_refreshes_old_generated_draft(self):
        from .models import BookingDriver
        BookingDriver.objects.create(booking=self.booking, first_name="Driver", last_name="One")
        BookingDriver.objects.create(booking=self.booking, first_name="Driver", last_name="Two")
        url = reverse("quotes:supplier_message", args=[self.booking.pk])
        expected = "Car rental booking request - Driver One // Driver Two"
        self.assertEqual(self.client.get(url).context["form"].initial["subject"], expected)
        self.client.post(url, {"recipient": "supplier@example.com",
            "subject": f"Car rental booking request {self.booking.booking_number}", "body": "Custom body"})
        response = self.client.get(url)
        self.assertEqual(response.context["form"].initial["subject"], expected)
        self.assertEqual(response.context["body"], "Custom body")

    def test_supplier_extra_uses_database_english_translation_in_new_and_saved_draft(self):
        from unittest.mock import patch
        from quotes.models import QuoteTemplate
        QuoteTemplate.objects.filter(language="English").update(is_active=False)
        QuoteTemplate.objects.create(name="Test English", language="English", is_active=True,
            presentation={"translations": {"TEST-SOURCE": "TEST-ENGLISH"}})
        extra = SimpleNamespace(supplier_visible_name="TEST-SOURCE", included_in_total=True,
            calculation_complete=True, calculated_price_gross=Decimal("0"), quantity=Decimal("1"))
        url = reverse("quotes:supplier_message", args=[self.booking.pk])
        manager = type(self.booking.extras)
        with patch.object(manager, "all", return_value=[extra]):
            self.assertIn("TEST-ENGLISH x", self.client.get(url).context["body"])
            self.client.post(url, {"recipient": "supplier@example.com", "subject": "Custom",
                                  "body": "Note\nTEST-SOURCE x 1"})
            extra.supplier_visible_name = "TEST-SOURCE"
            response = self.client.get(url)
            self.assertEqual(response.context["body"], "Note\nTEST-ENGLISH x 1")
            self.assertEqual(response.context["form"].initial["subject"], "Custom")

    def test_compact_message_includes_price_address_and_zero_deposit(self):
        Booking.objects.filter(pk=self.booking.pk).update(
            customer_address_snapshot="Example street 10", source_quote_snapshot={"deposit": "0", "deposit_currency": "PLN"})
        response = self.client.get(reverse("quotes:supplier_message", args=[self.booking.pk]))
        body = response.context["body"]
        self.assertTrue(body.startswith("Test\n"))
        self.assertIn("300=300 PLN // Deposit: 0 PLN", body)
        self.assertIn("Example street 10", body)
        self.assertNotIn("border crossing", body)

    def test_cross_border_message_uses_eu_countries(self):
        Booking.objects.filter(pk=self.booking.pk).update(
            source_quote_snapshot={"request": {"cross_border_requested": True}})
        response = self.client.get(reverse("quotes:supplier_message", args=[self.booking.pk]))
        self.assertIn("border crossing to EU countries", response.context["body"])
        self.assertNotIn("[specify countries]", response.context["body"])

    def send_data(self):
        url = reverse("quotes:supplier_message", args=[self.booking.pk])
        response = self.client.get(url)
        return url, {"recipient": "supplier@example.com", "subject": "Test reservation", "body": "Exact test message",
                     "action": "send", "send_token": response.context["send_token"]}

    def test_failed_notice_and_explicit_customer_only_retry(self):
        from unittest.mock import patch
        url, data = self.send_data()
        with patch("bookings.customer_submission_email.submission_email", side_effect=OSError()), self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, data)
        event = self.booking.history_events.get(description='Customer booking receipt delivery not confirmed')
        retry = reverse('quotes:retry_receipt', args=[self.booking.pk, event.pk])
        self.assertEqual(self.client.post(retry).status_code, 403)
        self.user.is_staff = True
        self.user.save()
        for page in [self.url, url]:
            response = self.client.get(page)
            self.assertContains(response, 'Отправка не подтверждена')
            self.assertContains(response, retry)
        self.assertEqual(self.client.get(retry).status_code, 405)
        self.client.post(retry)
        self.client.post(retry)
        self.assertEqual([m.to for m in mail.outbox], [['supplier@example.com'], ['test@example.com']])
        response = self.client.get(self.url)
        self.assertNotContains(response, retry)
        self.assertContains(response, '<time>', count=2)
        self.assertEqual(response.context['mail_panel']['event'].description, 'Customer booking receipt sent')

    def test_missing_notice_flag_only_after_transmission(self):
        self.assertNotContains(self.client.get(self.url), 'Проверьте почту.')
        url, data = self.send_data()
        self.client.post(url, data)
        self.assertContains(self.client.get(self.url), 'Проверьте почту.')
        self.assertEqual(len(mail.outbox), 1)

    def test_recording_manual_supplier_transmission_sends_only_customer_receipt(self):
        url, data = self.send_data()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(url, {**data, 'action': 'mark_manual'}), url)
            self.assertEqual(len(mail.outbox), 0)
        self.assertEqual([message.to for message in mail.outbox], [['test@example.com']])
        self.assertEqual(self.booking.supplier_deliveries.get().status, 'MANUAL')
        self.assertContains(self.client.get(self.url), 'Отмечено вручную')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.submission_email_status, Booking.SubmissionEmailStatus.SENT)

    def test_first_supplier_transmission_can_follow_a_manually_set_waiting_status(self):
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.WAITING_CONFIRMATION)
        url, data = self.send_data()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com'], ['test@example.com']])
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.submission_email_status, Booking.SubmissionEmailStatus.SENT)

    def test_send_uses_edited_text_records_history_and_waits_for_confirmation(self):
        url, data = self.send_data()
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].body, "Exact test message")
        self.assertEqual(mail.outbox[0].to, ["supplier@example.com"])
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "WAITING_CONFIRMATION")
        self.assertTrue(self.booking.history_events.filter(
            event_type=BookingHistoryEvent.EventType.STATUS_CHANGED,
            old_status=Booking.Status.DRAFT,
            new_status=Booking.Status.WAITING_CONFIRMATION,
            changes__operator_user_id=self.user.pk,
        ).exists())
        self.assertEqual(self.booking.supplier_booking_number, "")
        self.assertEqual(self.booking.total_price_gross, 300)
        self.assertContains(self.client.get(self.url), "Черновик → Ожидает подтверждения · operator")
        self.assertEqual(self.booking.supplier_deliveries.get().status, "SENT")
        self.client.post(url, data)
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_send_preserves_draft_and_does_not_change_status(self):
        from unittest.mock import patch
        from smtplib import SMTPException
        url, data = self.send_data()
        with patch("bookings.workspace.EmailMultiAlternatives.send", side_effect=SMTPException("test failure")):
            response = self.client.post(url, data)
        self.assertContains(response, "Отправка не подтверждена")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "DRAFT")
        self.assertEqual(self.booking.supplier_deliveries.get().status, "FAILED")
        self.assertFalse(self.booking.history_events.filter(
            event_type=BookingHistoryEvent.EventType.STATUS_CHANGED,
        ).exists())
        self.assertEqual(self.client.get(url).context["body"], data["body"])

    def test_reopened_page_does_not_send_same_message_twice(self):
        url, data = self.send_data()
        self.client.post(url, data)
        new_token = self.client.get(url).context['send_token']
        self.assertNotEqual(new_token, data['send_token'])
        response = self.client.post(url, {**data, 'send_token':new_token})
        self.assertContains(response, 'повторное письмо сейчас не отправлено')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.booking.supplier_deliveries.count(), 1)

    def test_explicit_resend_requires_new_token_and_confirmation(self):
        url, data = self.send_data()
        self.client.post(url, data)
        new_token = self.client.get(url).context['send_token']
        self.client.post(url, {**data,'send_token':new_token,'confirm_resend':'yes'})
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.booking.supplier_deliveries.count(), 2)

    def test_pending_message_cannot_be_sent_again_even_with_confirmation(self):
        from .models import SupplierEmailDelivery
        from uuid import uuid4
        url, data = self.send_data()
        SupplierEmailDelivery.objects.create(booking=self.booking, token=uuid4(),
            recipient=data['recipient'],subject=data['subject'],body=data['body'])
        response = self.client.post(url, {**data,'confirm_resend':'yes'})
        self.assertContains(response, 'повторное письмо сейчас не отправлено')
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.booking.supplier_deliveries.count(), 1)

    def test_saved_draft_uses_code_fallback_translation(self):
        from unittest.mock import patch
        from quotes.models import QuoteTemplate
        QuoteTemplate.objects.filter(language='English').update(is_active=False)
        QuoteTemplate.objects.create(name='TEST',language='English',is_active=True,
            presentation={'supplier_service_names':{'TEST-SEAT':'TEST-ENGLISH-SEAT'}})
        extra=SimpleNamespace(supplier_visible_name='שם לבדיקה',included_in_total=True,
            extra=SimpleNamespace(extra_code='TEST-SEAT'),quantity=1,calculation_complete=True,
            calculated_price_gross=Decimal('0'))
        url=reverse('quotes:supplier_message',args=[self.booking.pk])
        with patch.object(Booking,'extras',new_callable=lambda:property(lambda instance:SimpleNamespace(all=lambda:[extra]))):
            self.client.post(url,{'recipient':'supplier@example.com','subject':'TEST','body':'שם לבדיקה x 1'})
            extra.supplier_visible_name='שם לבדיקה'
            self.assertEqual(self.client.get(url).context['body'],'TEST-ENGLISH-SEAT x 1')

    def test_server_mail_block_does_not_mark_supplier_request_sent(self):
        from unittest.mock import patch
        from config.work_mail import WorkMailBlocked
        url, data = self.send_data()
        with patch('bookings.workspace.EmailMultiAlternatives.send', side_effect=WorkMailBlocked('TEST-SERVER-MAIL-BLOCKED')) as send:
            response = self.client.post(url, data)
        send.assert_called_once()
        self.assertContains(response, 'TEST-SERVER-MAIL-BLOCKED')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, 'DRAFT')
        self.assertEqual(self.booking.supplier_deliveries.get().status, 'FAILED')

    def test_two_recipients_receive_one_message_and_are_saved_in_history(self):
        url, data = self.send_data()
        data['recipient'] = 'first@example.com; second@example.com; first@example.com'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['first@example.com', 'second@example.com'])
        self.assertEqual(self.booking.supplier_deliveries.get().recipient, 'first@example.com; second@example.com')

    def test_bad_second_recipient_sends_nothing(self):
        url, data = self.send_data()
        data['recipient'] = 'first@example.com; not-an-email'
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self.booking.supplier_deliveries.exists())

    def test_change_message_uses_separate_addresses_and_falls_back_to_booking_addresses(self):
        self.supplier.booking_email = 'book1@example.com; book2@example.com'
        self.supplier.changes_email = 'change1@example.com; change2@example.com'
        self.supplier.save()
        url = reverse('quotes:supplier_message', args=[self.booking.pk])
        self.assertEqual(self.client.get(url).context['recipient'], self.supplier.booking_email)
        response = self.client.get(url + '?change=1')
        self.assertEqual(response.context['recipient'], self.supplier.changes_email)
        self.booking.supplier_booking_number = 'TEST-CHANGE'
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.save()
        self.client.post(url, {'recipient':self.supplier.changes_email, 'subject':'Test change','body':'Test body',
                              'change_mode':'1','action':'send','send_token':response.context['send_token']})
        self.assertEqual(mail.outbox[0].to, ['change1@example.com', 'change2@example.com'])
        self.supplier.changes_email = ''
        self.supplier.save()
        self.booking.history_events.filter(description='Supplier change draft saved').delete()
        self.assertEqual(self.client.get(url + '?change=1').context['recipient'], self.supplier.booking_email)

    def test_send_requires_recipient_and_valid_token(self):
        url, data = self.send_data()
        for changes in ({"recipient": ""}, {"send_token": "invalid"}):
            response = self.client.post(url, {**data, **changes})
            self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self.booking.supplier_deliveries.exists())

    def test_reservation_number_has_quick_link_from_list(self):
        response = self.client.get(reverse("quotes:booking_list"))
        self.assertContains(response, self.url + "#reservation-number")
        self.assertContains(response, "＋ Внести номер")
