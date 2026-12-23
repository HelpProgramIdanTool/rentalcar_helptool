from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from customers.models import Customer
from employees.models import Employee, SubAgent
from quotes.models import CustomerBookingSettings, Quote, QuoteOption
from suppliers.models import Supplier, SupplierExtra, SupplierExtraRate
from .models import Booking, BookingHistoryEvent
from .quote_conversion import rental_price_from_agreed_total
from . import test_quote_conversion as conversion_test_data


class AgreedTotalTests(SimpleTestCase):
    def test_rental_price_accounts_for_extras_and_surcharge(self):
        extras, surcharge = Decimal("40"), Decimal("15")
        self.assertEqual(rental_price_from_agreed_total(Decimal("425.25"), extras, surcharge), Decimal("370.25"))
        self.assertEqual(rental_price_from_agreed_total(Decimal("55"), extras, surcharge), Decimal("0"))
        with self.assertRaises(ValidationError):
            rental_price_from_agreed_total(Decimal("54.99"), extras, surcharge)


class ManualBookingTests(TestCase):
    def test_only_employee_is_selected_without_submitted_choice(self):
        Employee.objects.all().delete()
        Employee.objects.create(first_name='TEST', last_name='OWNER', role='OWNER_ADMIN')
        employee = Employee.objects.create(first_name='TEST', last_name='ONLY', role='SALES')
        data, response = self.review(order_source='EMPLOYEE', responsible='')
        self.assertEqual(response.context['form'].cleaned_data['responsible'], employee)
        self.assertEqual(response.context['form'].fields['responsible'].widget.attrs['data-only-employee'], employee.pk)
        Employee.objects.create(first_name='TEST', last_name='SECOND', role='SALES')
        response = self.client.post(self.url, {**data, 'responsible':''})
        self.assertIn('responsible', response.context['form'].errors)

    def test_clone_chain_preserves_offer_without_creating_more_offers(self):
        data,response=self.review()
        self.confirm(data,response)
        original=Booking.objects.get()
        quote=Quote.objects.create(customer=self.customer,pickup_datetime=original.pickup_datetime,
            return_datetime=original.return_datetime)
        Booking.objects.filter(pk=original.pk).update(source_quote=quote)
        parent=original
        for index in range(3):
            url=self.url+f'?clone={parent.pk}'
            form=self.client.get(url).context['form']
            payload={name:form[name].value() for name in form.fields if form[name].value() is not None and form[name].value() is not False}
            payload.update(customer_name='TEST CLONE',driver_1_name='TEST DRIVER')
            reviewed=self.client.post(url,payload)
            self.assertIsNotNone(reviewed.context['review_token'],reviewed.context['form'].errors)
            self.client.post(url,{**payload,'action':'create','confirm_price':'yes','review_token':reviewed.context['review_token']})
            clone=Booking.objects.latest('pk')
            self.assertEqual(clone.source_quote_id,quote.pk)
            self.assertEqual(clone.source_quote_snapshot['cloned_from_booking_id'],parent.pk)
            parent=clone
        self.assertEqual(Quote.objects.count(),1)
        self.assertEqual(quote.bookings.count(),4)
        self.assertEqual(len(mail.outbox),0)

    def test_manual_form_contains_one_name_and_reuses_entered_value_on_error(self):
        response=self.client.get(self.url)
        self.assertContains(response,'name="customer_name"',count=1)
        self.assertNotContains(response,'name="full_name"')
        response=self.client.post(self.url,{**self.data,'customer_name':'TEST-ENTERED-NAME','pickup_time':'bad'})
        self.assertEqual(response.context['form']['customer_name'].value(),'TEST-ENTERED-NAME')
        self.assertNotIn('customer_name',response.context['form'].errors)

    def test_return_calendar_is_present_and_same_day_requires_a_later_time(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'id="id_pickup_date_calendar"')
        self.assertContains(page, 'id="id_return_date_calendar"')
        self.assertContains(page, 'booking_dates.js')
        for date, time in (("2026-09-30", "11:00"), ("2026-10-01", "09:00")):
            response = self.client.post(self.url, {**self.data, "return_date": date, "return_time": time})
            self.assertIn("return_date", response.context["form"].errors)
            self.assertIsNone(response.context["review_token"])
        data, reviewed = self.review(return_date="2026-10-01", return_time="11:00")
        self.confirm(data, reviewed)
        self.assertEqual(Booking.objects.get().rental_days, 1)

    def setUp(self):
        # Reuse invented tariff data, then remove the offer entirely.
        conversion_test_data.QuoteConversionTests.setUp(self)
        QuoteOption.objects.all().delete()
        Quote.objects.all().delete()
        self.url = reverse("quotes:new_booking")
        token = self.client.get(self.url).context["form"]["entry_token"].value()
        self.data.update(supplier=self.supplier.pk, order_source="SELF", customer_name="Test Customer", driver_count=1,
                         driver_1_name="Test Driver", entry_token=token)

    def review(self, **changes):
        data = {**self.data, **changes}
        response = self.client.post(self.url, data)
        self.assertIsNotNone(response.context["review_token"], response.context["form"].errors)
        return data, response

    def confirm(self, data, response):
        return self.client.post(self.url, {**data, "action": "create", "confirm_price": "yes", "review_token": response.context["review_token"]})

    def test_manual_order_creates_no_offer_and_can_prepare_supplier_message(self):
        data, response = self.review()
        self.assertFalse(Booking.objects.exists())
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertIsNone(booking.source_quote_id)
        self.assertFalse(Quote.objects.exists())
        self.assertEqual(booking.created_by_user, self.user)
        self.assertEqual(booking.drivers.get().first_name, "Test")
        self.assertEqual(booking.total_price_gross, 300)
        message = self.client.get(reverse("quotes:supplier_message", args=[booking.pk]))
        self.assertContains(message, "Test Driver")
        self.assertEqual(len(mail.outbox), 0)
        self.confirm(data, response)
        self.assertEqual(Booking.objects.count(), 1)

    @override_settings(MAILERS={'default': {'BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}})
    def test_staff_entered_order_sends_one_receipt_to_the_order_email_after_supplier_send(self):
        self.supplier.booking_email = 'supplier@example.com'
        self.supplier.save(update_fields=['booking_email'])
        cfg = CustomerBookingSettings.objects.get()
        cfg.owner_email = 'owner@example.com'
        cfg.submission_email_copy['subject'] = 'TEST RECEIPT SUBJECT'
        cfg.save(update_fields=['owner_email', 'submission_email_copy'])
        data, reviewed = self.review(existing_customer=self.customer.pk, email='order-email@example.com')
        self.confirm(data, reviewed)
        booking = Booking.objects.get()
        self.assertIsNone(booking.source_quote_id)
        self.assertEqual(len(mail.outbox), 0)
        url = reverse('quotes:supplier_message', args=[booking.pk])
        preview = self.client.get(url).context
        fields = {key: preview[key] for key in ('recipient', 'subject', 'body', 'send_token')}
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(url, {**fields, 'action': 'send'}), url)
            self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com']])
        self.assertEqual([message.to for message in mail.outbox], [['supplier@example.com'], ['order-email@example.com']])
        receipt = mail.outbox[1]
        self.assertEqual(receipt.subject, 'TEST RECEIPT SUBJECT')
        self.assertEqual(receipt.reply_to, ['owner@example.com'])
        self.assertIn(booking.booking_number, receipt.body)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.WAITING_CONFIRMATION)
        self.assertEqual(booking.submission_email_status, Booking.SubmissionEmailStatus.SENT)

        token = self.client.get(url).context['send_token']
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.client.post(url, {**fields, 'action': 'send', 'send_token': token,
                                                       'confirm_resend': 'yes'}), url)
        self.assertEqual([message.to for message in mail.outbox],
                         [['supplier@example.com'], ['order-email@example.com'], ['supplier@example.com']])

    def test_agreed_total_for_group_without_rates_includes_selected_fees(self):
        self.rate.delete()
        self.supplier.default_currency = "EUR"
        self.supplier.save(update_fields=["default_currency"])
        extra = SupplierExtra.objects.create(
            supplier=self.supplier, extra_code="SNOW_CHAINS", name="TEST CHAINS",
        )
        SupplierExtraRate.objects.create(
            extra=extra, calculation_type="PER_RENTAL", amount_gross=40,
            currency="EUR", valid_from="2026-01-01",
        )
        page = self.client.get(self.url)
        self.assertContains(page, 'name="agreed_total_gross"', count=1)
        self.assertIn(self.group, page.context["form"].fields["vehicle_group"].queryset)
        missing = self.client.post(self.url, self.data)
        self.assertContains(missing, "Укажите согласованную итоговую цену")
        self.assertFalse(Booking.objects.exists())

        data, reviewed = self.review(
            agreed_total_gross="425,25", extra_choices=["SNOW_CHAINS"],
            manual_adjustment_label="TEST SURCHARGE", manual_adjustment_amount="15",
        )
        self.assertEqual(reviewed.context["result"]["total"], Decimal("425.25"))
        self.assertEqual(reviewed.context["result"]["deposit_amount"], Decimal("300"))
        self.assertContains(reviewed, "Цена согласована вручную")
        self.confirm({**data, "agreed_total_gross": "430"}, reviewed)
        self.assertFalse(Booking.objects.exists())

        self.confirm(data, reviewed)
        booking = Booking.objects.get()
        self.assertIsNone(booking.vehicle_rate_id)
        self.assertEqual(booking.price_calculation_status, Booking.PriceCalculationStatus.OVERRIDDEN)
        self.assertEqual(booking.manual_vehicle_price_gross, Decimal("370.25"))
        self.assertEqual(booking.extras.get().calculated_price_gross, Decimal("40"))
        self.assertEqual(booking.total_price_gross, Decimal("425.25"))
        self.assertEqual(booking.currency, "EUR")
        self.assertTrue(booking.history_events.filter(event_type=BookingHistoryEvent.EventType.PRICE_OVERRIDE).exists())
        message = self.client.get(reverse("quotes:supplier_message", args=[booking.pk]))
        self.assertIn("370.25+40+15=425.25 EUR", message.context["body"])
        self.assertIn("Deposit: 300.00 PLN", message.context["body"])
        clone = self.client.get(self.url, {"clone": booking.pk})
        self.assertIsNone(clone.context["form"]["agreed_total_gross"].value())
        self.assertEqual(len(mail.outbox), 0)

    def test_agreed_total_does_not_allow_a_service_with_no_price(self):
        SupplierExtra.objects.create(
            supplier=self.supplier, extra_code="SNOW_CHAINS", name="TEST CHAINS",
        )
        response = self.client.post(self.url, {**self.data, "agreed_total_gross": "425", "extra_choices": ["SNOW_CHAINS"]})
        self.assertContains(response, "TEST CHAINS: Нет подходящего тарифа")
        self.assertIsNone(response.context["review_token"])
        self.assertFalse(Booking.objects.exists())

    def test_clone_prefills_trip_but_requires_new_identity_and_review(self):
        data, review = self.review(flight_number="TEST123", hotel_name="TEST HOTEL",
                                   return_hotel_name="RETURN HOTEL")
        self.confirm(data, review)
        original = Booking.objects.get()
        url = self.url + f"?clone={original.pk}"
        response = self.client.get(url)
        form = response.context["form"]
        self.assertEqual(Booking.objects.count(), 1)
        for field, expected in (("flight_number", "TEST123"), ("hotel_name", "TEST HOTEL"),
                                ("return_hotel_name", "RETURN HOTEL"),
                                ("phone_1", original.customer_phone_1_snapshot),
                                ("email", original.customer_email_snapshot)):
            self.assertEqual(form[field].value(), expected)
        self.assertFalse(form["customer_name"].value())
        self.assertNotIn("existing_customer", form.fields)
        self.assertNotContains(response, 'name="customer"')

        self.assertNotContains(response, 'name="existing_customer"')
        self.assertFalse(form["driver_1_name"].value())
        self.assertNotEqual(form["entry_token"].value(), data["entry_token"])
        copied = {name: field.value() for name, field in ((name, form[name]) for name in form.fields)}
        copied = {name: value for name, value in copied.items() if value is not None and value is not False}
        copied.update(customer_name="Other Customer", driver_1_name="Other Driver")
        reviewed = self.client.post(url, copied)
        self.assertIsNotNone(reviewed.context["review_token"], reviewed.context["form"].errors)
        created = self.client.post(url, {**copied, "action": "create", "confirm_price": "yes",
                                       "review_token": reviewed.context["review_token"]})
        self.assertEqual(created.status_code, 302)
        clone = Booking.objects.exclude(pk=original.pk).get()
        self.assertNotEqual(clone.customer_id, original.customer_id)
        self.assertEqual(clone.flight_number, "TEST123")
        self.assertEqual(clone.drivers.get().first_name, "Other")
        self.assertEqual(clone.status, Booking.Status.DRAFT)
        self.assertEqual(clone.supplier_booking_number, "")
        original.refresh_from_db()
        self.assertEqual(original.drivers.get().first_name, "Test")
        self.assertEqual(len(mail.outbox), 0)

    def test_resubmitting_hidden_manual_order_does_not_create_duplicate(self):
        data, review = self.review()
        self.confirm(data, review)
        booking = Booking.objects.get()
        Booking.all_objects.filter(pk=booking.pk).update(is_archived=True)
        self.confirm(data, review)
        self.assertEqual(Booking.all_objects.count(), 1)
        self.assertFalse(Booking.objects.exists())

    def test_clone_keeps_seat_details_and_can_remove_seat(self):
        extra = SupplierExtra.objects.create(supplier=self.supplier, extra_code="CHILD_SEAT", name="Test seat")
        SupplierExtraRate.objects.create(extra=extra, calculation_type="PER_RENTAL",
                                         amount_gross=10, valid_from="2026-01-01")
        data, review = self.review(extra_choices=["CHILD_SEAT"], child_seat_quantity=1,
                                  child_seat_1_age="3", child_seat_1_height="100",
                                  child_seat_1_type_number="TEST-SEAT")
        self.confirm(data, review)
        original = Booking.objects.get()
        url = self.url + f"?clone={original.pk}"
        form = self.client.get(url).context["form"]
        self.assertEqual(form["extra_choices"].value(), ["CHILD_SEAT"])
        self.assertEqual(form["child_seat_1_type_number"].value(), "TEST-SEAT")
        changed = {**data, "entry_token": form["entry_token"].value(), "extra_choices": [],
                   "child_seat_quantity": 0, "customer_name": "Next Customer", "driver_1_name": "Next Driver"}
        review = self.client.post(url, changed)
        self.assertIsNotNone(review.context["review_token"], review.context["form"].errors)
        self.client.post(url, {**changed, "action": "create", "confirm_price": "yes",
                              "review_token": review.context["review_token"]})
        clone = Booking.objects.exclude(pk=original.pk).get()
        self.assertFalse(clone.extras.filter(extra=extra).exists())
        self.assertTrue(original.extras.filter(extra=extra).exists())

    def test_two_drivers_and_young_driver_are_visible_saved_and_priced(self):
        extra = SupplierExtra.objects.create(
            supplier=self.supplier, extra_code="YOUNG_DRIVER", name="Young driver fee",
        )
        SupplierExtraRate.objects.create(
            extra=extra, calculation_type="PER_DRIVER_DAY", amount_gross=10,
            valid_from="2026-01-01",
        )
        page = self.client.get(self.url)
        self.assertContains(page, 'name="driver_1_name"')
        self.assertContains(page, 'name="driver_1_age"')
        self.assertContains(page, 'name="driver_1_license_months"')
        data, response = self.review(
            driver_count=2, driver_1_name="First Driver", driver_2_name="Second Driver",
            driver_2_young="on",
        )
        self.assertEqual(response.context["result"]["total"], 330)
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertEqual(booking.drivers.count(), 2)
        self.assertFalse(booking.drivers.get(display_order=1).young_driver_status)
        self.assertTrue(booking.drivers.get(display_order=2).young_driver_status)
        self.assertEqual(booking.total_price_gross, 330)

    def test_employee_owner_and_actual_creator_are_separate(self):
        owner = Employee.objects.create(first_name="Sales", last_name="Person", role="SALES")
        data, response = self.review(order_source="EMPLOYEE", responsible=owner.pk)
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertEqual(booking.salesperson_employee, owner)
        self.assertEqual(booking.created_by_user, self.user)

    def test_subagent_has_separate_contact_in_supplier_message(self):
        agent = SubAgent.objects.create(name="Test partner", phone="+48000000000")
        data, response = self.review(order_source="SUBAGENT", sub_agent=agent.pk)
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertEqual(booking.sub_agent, agent)
        message = self.client.get(reverse("quotes:supplier_message", args=[booking.pk]))
        self.assertIn("+48000000000 (Sub-agent)", message.context["body"])

    def test_selected_customer_is_not_overwritten(self):
        original_email = self.customer.email
        data, response = self.review(existing_customer=self.customer.pk, email="edited@example.com")
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertEqual(booking.customer_id, self.customer.pk)
        self.assertEqual(booking.customer_email_snapshot, "edited@example.com")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.email, original_email)

    def test_new_customer_is_not_merged_on_shared_email(self):
        before = Customer.objects.count()
        data, response = self.review(email=self.customer.email)
        self.confirm(data, response)
        self.assertEqual(Customer.objects.count(), before + 1)

    def test_required_employee_or_subagent_and_supplier_validation(self):
        for changes, field in (({"order_source": "EMPLOYEE"}, "responsible"),
                               ({"order_source": "SUBAGENT"}, "sub_agent"),
                               ({"driver_count": 2}, "driver_2_name")):
            response = self.client.post(self.url, {**self.data, **changes})
            self.assertIn(field, response.context["form"].errors)
        self.assertFalse(Booking.objects.exists())

    def test_modified_request_requires_new_confirmation(self):
        data, response = self.review()
        self.confirm({**data, "return_date": "2026-10-05"}, response)
        self.assertFalse(Booking.objects.exists())

    def test_token_cannot_be_used_by_another_user(self):
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        response = self.client.post(self.url, self.data)
        self.assertContains(response, "Форма устарела")
        self.assertFalse(Booking.objects.exists())

    def test_existing_customer_can_prefill_form_and_login_is_required(self):
        response = self.client.get(self.url, {"customer": self.customer.pk})
        self.assertEqual(response.context["form"]["email"].value(), self.customer.email)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_group_of_another_supplier_is_rejected(self):
        supplier = Supplier.objects.create(supplier_code="OTHER", supplier_name="Other supplier")
        response = self.client.post(self.url, {**self.data, "supplier": supplier.pk})
        self.assertIn("vehicle_group", response.context["form"].errors)
        self.assertFalse(Booking.objects.exists())

    def test_missing_deposit_uses_popup_without_creating_customer_or_order(self):
        self.group.deposit_amount = None
        self.group.save(update_fields=["deposit_amount"])
        count = Customer.objects.count()
        response = self.client.post(self.url, self.data)
        self.assertTrue(response.context["deposit_pending"])
        self.assertIsNone(response.context["review_token"])
        self.assertEqual(Customer.objects.count(), count)
        self.assertFalse(Booking.objects.exists())

    def test_new_order_always_has_no_supplier_reservation_number(self):
        data, response = self.review(supplier_booking_number="injected-number")
        self.assertNotIn("supplier_booking_number", response.context["form"].fields)
        self.confirm(data, response)
        self.assertEqual(Booking.objects.get().supplier_booking_number, "")

    def test_vehicle_note_survives_creation_and_appears_in_supplier_message(self):
        data, response = self.review(vehicle_note="SEDAN", pickup_date="01-10-2026", return_date="04-10-2026")
        self.confirm(data, response)
        booking = Booking.objects.get()
        self.assertEqual(booking.source_quote_snapshot["request"]["vehicle_note"], "SEDAN")
        message = self.client.get(reverse("quotes:supplier_message", args=[booking.pk]))
        self.assertIn("SEDAN", message.context["body"])

    def test_invoice_fields_start_hidden_but_checkbox_is_visible(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'data-field="invoice_name" hidden')
        self.assertContains(response, 'id="id_wants_invoice"')
        self.assertContains(response, 'placeholder="ДД.ММ.ГГГГ"')

    def test_compact_customer_and_location_fields(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'name="customer_name"')
        self.assertNotContains(response, 'name="first_name"')
        self.assertNotContains(response, 'name="last_name"')
        self.assertContains(response, "+ Добавить телефон")
        self.assertContains(response, "Отель при получении")
        self.assertContains(response, "Отель при возврате")
        data, reviewed = self.review(hotel_name="Pickup Test Hotel", return_hotel_name="Return Test Hotel")
        self.confirm(data, reviewed)
        booking = Booking.objects.get()
        self.assertEqual(booking.customer_name_snapshot, "Test Customer")
        self.assertEqual(booking.hotel_name, "Pickup Test Hotel")
        self.assertEqual(booking.return_hotel_name, "Return Test Hotel")
